"""OpenHands SDK subprocess. Imported only by the external checkout's Python."""

from collections import deque
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import NAMESPACE_URL, uuid5

from agent_runtime_toolkits.collectors.boundaries import byte_count, context_size, observer, request_snapshot

with observer.span("sdk_import"):
    from openhands.sdk import LLM, Action, Agent, Conversation, Observation, Tool, ToolDefinition
    from openhands.sdk.event import ActionEvent
    from openhands.sdk.event.conversation_error import ConversationErrorEvent
    from openhands.sdk.tool import ToolExecutor, register_tool


class ObservedLLM(LLM):
    """Observe synchronous Chat Completions at the SDK's formatted transport boundary."""

    enforce_cost: bool = False

    def generate(self, *args, **kwargs):
        observer.turn += 1
        observer.request_id = None
        observer.attempt = 0
        with observer.span("model_turn") as turn:
            metrics = self.session_for(kwargs.get("call_context")).metrics
            before = metrics.accumulated_cost
            # With no callback the SDK silently turns streaming off.
            if kwargs.get("on_token") is None:
                kwargs["on_token"] = lambda chunk: None
            response = super().generate(*args, **kwargs)
            # An OpenAI-compatible endpoint can report tokens without a price.
            # Fill only missing charges in the ledger checked by Conversation.
            if metrics.accumulated_cost == before:
                usage = response.raw_response.get("usage") or {}
                cost = ((usage.get("prompt_tokens") or 0) * self.input_cost_per_token
                        + (usage.get("completion_tokens") or 0) * self.output_cost_per_token)
                if cost > 0:
                    metrics.add_cost(cost)
                else:
                    turn["cost_missing"] = True
                    if self.enforce_cost:
                        raise ValueError("Missing token usage for OpenHands budget enforcement")
            with observer.span("parse_actions") as parsed:
                calls = response.message.tool_calls or []
                parsed["tool_call_ids"] = [call.id for call in calls]
            turn.update(request_id=observer.request_id, action_count=len(calls),
                        cost=metrics.accumulated_cost - before)
            return response

    def _transport_call(self, *, messages, **kwargs):
        if not kwargs.get("enable_streaming") or not kwargs.get("stream"):
            raise RuntimeError("OpenHands attempted a non-streaming model request")
        if observer.attempt >= self.num_retries:
            raise RuntimeError("OpenHands model attempt budget exhausted")
        observer.attempt += 1
        observer.request_id = f"{observer.turn}.{observer.attempt}"
        with observer.span("context_measure") as context:
            if observer.path:
                context.update(context_size(messages), tool_definition_bytes=byte_count(kwargs.get("tools") or []))
                trajectory = observer.path.with_name("events.jsonl")
                context["trajectory_bytes_at_request"] = trajectory.stat().st_size if trajectory.is_file() else None
        with observer.span("model_request", model=self.model, attempt=observer.attempt, streaming=True,
                           max_output_tokens=kwargs.get("max_tokens", kwargs.get("max_completion_tokens"))) as request:
            callback = kwargs.pop("on_token")
            start = time.monotonic_ns()
            saved = None

            def on_chunk(chunk):
                nonlocal saved
                for choice in chunk.choices:
                    delta = choice.delta
                    kind = ("thinking_delta" if getattr(delta, "reasoning_content", None) else
                            "text_delta" if getattr(delta, "content", None) else
                            "toolcall_delta" if getattr(delta, "tool_calls", None) else None)
                    if kind:
                        elapsed = time.monotonic_ns() - start
                        request.setdefault("first_content_ns", elapsed)
                        request.setdefault("first_content_event", kind)
                        request["last_content_ns"] = elapsed
                        if saved is None or elapsed - saved >= 1_000_000_000:
                            saved = elapsed
                            observer.progress(first_content_ns=request["first_content_ns"],
                                              first_content_event=request["first_content_event"],
                                              last_content_ns=elapsed)
                callback(chunk)

            response = super()._transport_call(messages=messages, on_token=on_chunk, **kwargs)
            if saved is None:
                from openhands.sdk.llm.exceptions import LLMNoResponseError
                raise LLMNoResponseError("No usable streaming content received")
            request["stop_reason"] = response.choices[0].finish_reason
            usage = response.get("usage") or {}
            details = usage.get("prompt_tokens_details") or {}
            cached = details.get("cached_tokens") if isinstance(details, dict) else getattr(details, "cached_tokens", None)
            writes = details.get("cache_write_tokens") if isinstance(details, dict) else getattr(details, "cache_write_tokens", None)
            completion = usage.get("completion_tokens_details") or {}
            reasoning = completion.get("reasoning_tokens") if isinstance(completion, dict) else getattr(completion, "reasoning_tokens", None)
            request.update(response_id=response.id, cache_write_tokens=writes, reasoning_tokens=reasoning, cached_tokens=cached, **{key: usage.get(key) for key in
                           ("prompt_tokens", "completion_tokens", "total_tokens")})
            return response


def docker_env():
    return {name: os.environ[name] for name in ("PATH", "HOME")}


def run_shell(container, command):
    # Drain stdout and stderr without buffering unbounded task output on the host.
    output = bytearray()
    size = 0
    digest = sha256()
    with subprocess.Popen(["docker", "exec", container, "sh", "-c", command],
                          env=docker_env(), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        while chunk := process.stdout.read(65536):
            size += len(chunk)
            if observer.path:
                digest.update(chunk)
            output.extend(chunk[:32768 - len(output)])
    return process.returncode, output, size, digest.hexdigest()


class ShellAction(Action):
    command: str


class ShellObservation(Observation):
    pass


class ShellExecutor(ToolExecutor[ShellAction, ShellObservation]):
    def __init__(self, container, cwd):
        self.cwd = cwd
        self.container = container
        self.calls = deque()

    def __call__(self, action, conversation=None):
        # The agent dispatches actions serially, in ActionEvent order.
        call_id = self.calls.popleft()
        with observer.span("tool_dispatch", tool_call_id=call_id, tool="shell") as dispatch:
            start = time.monotonic_ns()
            dispatch["before"] = request_snapshot()
            dispatch["before_wait_ns"] = time.monotonic_ns() - start
            try:
                with observer.span("tool_execute", tool_call_id=call_id, tool="shell",
                                   before=dispatch["before"], command_bytes=byte_count(action.command)) as result:
                    code, data, size, digest = run_shell(self.container, action.command)
                    if observer.path:
                        result["argument_bytes"] = byte_count({"command": action.command})
                        result["exec_steps"] = [dict(argv=["sh", "-c", action.command], cwd=self.cwd,
                            env={}, output_mode="merged", output_bytes=size, output_sha256=digest, returncode=code)]
                    result.update(returncode=code, combined_output_bytes=size)
                    if code:
                        dispatch["status"] = result["status"] = "error"
            finally:
                start = time.monotonic_ns()
                dispatch["after"] = request_snapshot()
                dispatch["after_wait_ns"] = time.monotonic_ns() - start
        with observer.span("format_observations") as formatted:
            output = data.decode(errors="replace")
            omitted = size - len(data)
            if omitted:
                output += f"\n[{omitted} bytes omitted]"
            output += f"\n[exit code {code}]"
            formatted["observations"] = [{"tool_call_id": call_id, "observation_returncode": code,
                                          "observation_bytes": byte_count(output), "elided_bytes": omitted}]
            return ShellObservation.from_text(output, is_error=code != 0)


class ShellTool(ToolDefinition[ShellAction, ShellObservation]):
    @classmethod
    def create(cls, executor):
        return [cls(description="Execute a command with sh in the task directory. Each call uses a fresh shell.",
                    action_type=ShellAction, observation_type=ShellObservation, executor=executor)]


def start_container(config):
    with observer.span("container_start"):
        container = subprocess.check_output(
            ["docker", "run", "-d", *config["dockerArgs"], "--workdir", config["cwd"],
             "--entrypoint", "sleep", config["image"], str(config["timeout"] + 90)],
            env=docker_env(), stdin=subprocess.DEVNULL, text=True,
        ).strip()
        if not re.fullmatch("[0-9a-f]{64}", container):
            raise RuntimeError("Invalid task container ID")
    with observer.span("wait_for_sampler"):
        ready = Path(config["ready"])
        deadline = time.monotonic() + config["timeout"]
        while not ready.is_file():
            if time.monotonic() >= deadline:
                raise TimeoutError("Sampler did not release the OpenHands container")
            time.sleep(0.05)
    return container


def main(config_path, model, cost_limit, task):
    runtime = Path(config_path).parent
    config = json.loads(Path(config_path).read_bytes())
    api_key = os.environ.pop("ART_OPENHANDS_KEY")
    budget = json.loads(cost_limit)
    executor = ShellExecutor(start_container(config), config["cwd"])
    register_tool(ShellTool.name, ShellTool.create(executor)[0])
    result = {"status": "Error", "reason": None}

    def record(event):
        if isinstance(event, ActionEvent) and isinstance(event.action, ShellAction):
            executor.calls.append(event.tool_call_id)
        if isinstance(event, ConversationErrorEvent):
            result["reason"] = event.code
        with observer.span("trajectory_write"), (runtime / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(event.model_dump_json() + "\n")

    try:
        with observer.span("model_init"):
            llm = ObservedLLM(model="openai/" + model, api_key=api_key,
                              api_mode="chat", native_tool_calling=True, enforce_cost=budget is not None,
                              **config["llm"])
        agent = Agent(llm=llm, tools=[Tool(name=ShellTool.name)], tool_concurrency_limit=1)
        workspace = runtime / "sdk"
        workspace.mkdir()
        # The SDK uses its conversation UUID as the provider's prompt_cache_key.
        tape = os.environ.pop("ART_OPENHANDS_TAPE", None)
        conversation_id = uuid5(NAMESPACE_URL, "art:" + tape) if tape else None
        with observer.span("session_init"):
            conversation = Conversation(agent=agent, workspace=workspace, callbacks=[record], visualizer=None,
                                    conversation_id=conversation_id,
                                    # The SDK requires an integer and defaults to 500 iterations.
                                    max_iteration_per_run=config["stepLimit"] or sys.maxsize,
                                    max_budget_per_run=budget)
        try:
            with observer.span("session_ready"):
                conversation.send_message(task)
            # SDK 1.68 auto-registers only exact LLM instances, skipping subclasses.
            # Include our observed model in the native per-run budget check.
            if llm.usage_id not in conversation.llm_registry.sessions:
                conversation.llm_registry.add(llm)
            conversation.run()
            state = conversation.state.execution_status.value
            result["reason"] = result["reason"] or state
            result["cost"] = conversation.conversation_stats.get_combined_metrics().accumulated_cost
            if result["reason"] in {"MaxIterationsReached", "MaxBudgetReached"}:
                result["status"] = "LimitsExceeded"
            elif state == "finished":
                result["status"] = "Completed"
        finally:
            conversation.close()
    except Exception as exc:
        result["reason"] = result["reason"] or type(exc).__name__
        raise
    finally:
        result["turns"] = observer.turn
        (runtime / "exit.json").write_text(json.dumps(result), encoding="utf-8")
    return int(result["status"] == "Error")


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
