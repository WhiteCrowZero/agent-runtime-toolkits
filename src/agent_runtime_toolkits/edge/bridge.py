"""SDK-specific Python entry points. No provider credentials in this process."""
import asyncio
import json
import os
from pathlib import Path
import sys
from urllib.request import Request, urlopen

home = Path.home()
config = json.loads((home / "bridge.json").read_text())
base = config["url"]
model = config["model"]
prompt = config["prompt"]


def invoke(action):
    with urlopen(Request(base + "/tool", json.dumps({"action": action}).encode(),
                         {"Content-Type": "application/json"})) as response:
        return response.read().decode()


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
            kwargs["on_token"] = kwargs.get("on_token") or (lambda token: None)
            return super().generate(*args, **kwargs)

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
    conversation = Conversation(agent=agent, workspace=home, visualizer=None,
                                max_iteration_per_run=sys.maxsize)
    try:
        conversation.send_message(prompt)
        conversation.run()
        status = conversation.state.execution_status.value
        if status != "finished":
            raise RuntimeError(status)
    finally:
        conversation.close()


async def nano():
    from nanobot.agent.context import ContextBuilder
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.model_runtime import ModelRuntimeResolver
    from nanobot.agent.tools.base import Tool
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.bus.queue import MessageBus
    from nanobot.config.schema import AgentDefaults
    from nanobot.providers.openai_compat_provider import OpenAICompatProvider
    from nanobot.session.manager import SessionManager

    class Workload(Tool):
        name = "workload"
        description = config["description"]
        parameters = config["schema"]

        async def execute(self, action, **kwargs):
            return await asyncio.to_thread(invoke, action)

    provider = OpenAICompatProvider(api_key="local", api_base=base + "/v1", default_model=model)
    # WSL mountinfo sometimes has spaces in non-cgroup filesystem options.
    # Keep upstream sizing and all real cgroup entries, ignoring unrelated mounts.
    from nanobot.session import snapshot_capacity as sizing
    try:
        sizing.snapshot_capacity()
    except ValueError:
        proc = Path("/proc/self")
        (home / "cgroup").write_bytes((proc / "cgroup").read_bytes())
        (home / "mountinfo").write_text("".join(
            line for line in (proc / "mountinfo").read_text().splitlines(True)
            if " - cgroup " in line or " - cgroup2 " in line))
        read = sizing._cgroup_limits
        sizing._cgroup_limits = lambda _: read(home)
        try:
            sizing.snapshot_capacity()
        finally:
            sizing._cgroup_limits = read

    workspace = home / "workspace"
    workspace.mkdir()
    settings = AgentDefaults(workspace=str(workspace), model=model)
    resolver = ModelRuntimeResolver.from_provider(provider, model=model,
                                                 context_window_tokens=settings.context_window_tokens)
    tools = ToolRegistry()
    tools.register(Workload())
    agent = AgentLoop(bus=MessageBus(), context_builder=ContextBuilder(workspace),
                      runtime_resolver=resolver, session_manager=SessionManager(workspace),
                      tool_registry=tools, settings=settings)
    if not agent.auto_compact.enabled:
        raise RuntimeError("nanobot auto-compact disabled")

    async def stream(text):
        print(text, end="", flush=True)

    await agent.process_direct(prompt, on_stream=stream)


if __name__ == "__main__":
    if sys.argv[1] == "openhands":
        openhands()
    else:
        asyncio.run(nano())
