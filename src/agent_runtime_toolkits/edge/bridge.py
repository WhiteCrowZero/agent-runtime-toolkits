"""Launch OpenHands with its own MCP client and multimodal message types."""

import json
from pathlib import Path

from openhands.sdk import Agent, Conversation, LLM
from openhands.sdk.context.condenser import LLMSummarizingCondenser
from openhands.sdk.llm import ImageContent, Message, TextContent


def openhands():
    home = Path.home()
    config = json.loads((home / "bridge.json").read_text(encoding="utf-8"))
    image = config.get("image")
    llm = LLM(
        model="openai/" + config["model"], api_key="local", base_url=config["url"] + "/v1",
        stream=True, api_mode="chat", native_tool_calling=True, num_retries=1,
        capability_overrides={"supports_vision": bool(image)},
    )
    server = dict(transport="streamable-http", url=config.get("tool_url", config["url"]) + "/mcp")
    agent = Agent(llm=llm, tools=[], mcp_config={"edge": server}, condenser=LLMSummarizingCondenser(llm=llm))
    # Without a consumer this SDK disables streaming. Discard deltas immediately.
    conversation = Conversation(agent=agent, workspace=home, visualizer=None, token_callbacks=[lambda _: None])
    try:
        content = [TextContent(text=config["prompt"])]
        if image:
            url = f"data:{image['mimeType']};base64,{image['data']}"
            content.append(ImageContent(image_urls=[url]))
        conversation.send_message(Message(role="user", content=content))
        conversation.run()
        status = conversation.state.execution_status.value
        if status != "finished":
            raise RuntimeError(status)
    finally:
        conversation.close()


if __name__ == "__main__":
    openhands()
