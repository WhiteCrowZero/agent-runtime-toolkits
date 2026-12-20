"""SDK-specific Python entry points. No provider credentials in this process."""
import json
from pathlib import Path
from urllib.request import Request, urlopen

home = Path.home()
config = json.loads((home / "bridge.json").read_text(encoding="utf-8"))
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
    conversation = Conversation(agent=agent, workspace=home, visualizer=None)
    try:
        conversation.send_message(prompt)
        conversation.run()
        status = conversation.state.execution_status.value
        if status != "finished":
            raise RuntimeError(status)
    finally:
        conversation.close()


if __name__ == "__main__":
    openhands()
