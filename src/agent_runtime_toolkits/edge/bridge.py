"""SDK-specific Python entry points. No provider credentials in this process."""
import json
from pathlib import Path
from urllib.request import Request, HTTPRedirectHandler, build_opener
import time
from uuid import uuid4

home = Path.home()
config = json.loads((home / "bridge.json").read_text(encoding="utf-8"))
base = config["url"]
model = config["model"]
prompt = config["prompt"]


events = []
dropped = 0


def mark(kind):
    global dropped
    if config.get("native_events", "default") != "default":
        if len(events) < 2048:
            events.append(dict(type=kind, mono_ns=time.monotonic_ns()))
        else:
            dropped += 1


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def invoke(action):
    url = config["tool_url"] + "/v1/tools/call" if "tool_url" in config else base + "/tool"
    req = Request(url, json.dumps({"action": action}).encode(), {"Content-Type": "application/json",
                  "Idempotency-Key": uuid4().hex})
    mark("tool_send")
    with build_opener(NoRedirect).open(req) as response:
        text = response.read().decode()
    mark("tool_receive")
    return text


def openhands():
    from openhands.sdk import Agent, Conversation, Tool, Action, Observation, ToolDefinition, LLM
    from openhands.sdk.context.condenser import LLMSummarizingCondenser
    from openhands.sdk.tool import ToolExecutor, register_tool

    class StreamingLLM(LLM):
        @property
        def requires_streaming(self):
            # Prevent the summary validator from silently switching to a JSON call.
            return True

        def generate(self, *args, **kwargs):
            original = kwargs.get("on_token")
            first = True

            def on_token(token):
                nonlocal first
                choices = getattr(token, "choices", None) if first else None
                delta = getattr(choices[0], "delta", None) if choices else None
                if first and ((isinstance(token, str) and token) or getattr(delta, "content", None)
                              or getattr(delta, "tool_calls", None)):
                    first = False
                    mark("first_token")
                if original:
                    return original(token)

            kwargs["on_token"] = on_token
            mark("generate_start")
            try:
                return super().generate(*args, **kwargs)
            finally:
                mark("generate_end")

    class ActionInput(Action):
        action: str

    class Result(Observation):
        pass

    class Execute(ToolExecutor[ActionInput, Result]):
        def __call__(self, action, conversation=None):
            return Result.from_text(invoke(action.action))

    class WorkloadTool(ToolDefinition[ActionInput, Result]):
        @classmethod
        def create(cls):
            return [cls(description=config["description"], action_type=ActionInput,
                        observation_type=Result, executor=Execute())]

    register_tool(WorkloadTool.name, WorkloadTool.create()[0])
    llm = StreamingLLM(model="openai/" + model, api_key="local", base_url=base + "/v1",
                       stream=True, api_mode="chat", native_tool_calling=True, num_retries=1)
    condenser = LLMSummarizingCondenser(llm=llm)
    agent = Agent(llm=llm, tools=[Tool(name=WorkloadTool.name)], condenser=condenser)
    if not agent.condenser.llm.stream:
        raise RuntimeError("OpenHands disabled streaming")
    conversation = Conversation(agent=agent, workspace=home, visualizer=None)
    try:
        mark("ready")
        conversation.send_message(prompt)
        conversation.run()
        status = conversation.state.execution_status.value
        if status != "finished":
            raise RuntimeError(status)
    finally:
        conversation.close()
        if events:
            events.append(dict(type="drops", count=dropped))
            (home / "milestones.json").write_text(json.dumps(events))


if __name__ == "__main__":
    openhands()
