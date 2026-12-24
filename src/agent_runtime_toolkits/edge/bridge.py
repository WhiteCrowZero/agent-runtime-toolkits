"""Launch OpenHands with its own MCP client and multimodal message types."""

import json
import os
import sys
from pathlib import Path

from openhands.sdk import Agent, Conversation, LLM
from openhands.sdk.context.condenser import LLMSummarizingCondenser
from openhands.sdk.llm import ImageContent, Message, TextContent
from openhands.tools.preset.default import get_default_tools


def mark(event):
    if fd := os.getenv("ART_PHASE_FD"):
        os.write(int(fd), event)


def openhands(config):
    home = Path.home()
    image = config.get("image")
    capabilities = {"supports_vision": bool(image or config.get("current_frame"))}
    options, limits = {}, {}
    if budget := config.get("comparison"):
        options.update(max_input_tokens=budget["context_window"], max_output_tokens=budget["max_output_tokens"],
                       temperature=budget["temperature"], top_p=budget["top_p"],
                       reasoning_effort=budget["reasoning_effort"])
        limits["max_iteration_per_run"] = budget["max_tool_iterations"]
    # DeepSeek aliases such as deepseek-flash miss the SDK model allowlist.
    if config.get("provider_protocol") == "deepseek":
        capabilities["send_reasoning_content"] = True
    llm = LLM(
        model="openai/" + config["model"], api_key="local", base_url=config["url"] + "/v1",
        stream=True, api_mode="chat", native_tool_calling=True, num_retries=1,
        capability_overrides=capabilities, **options,
    )
    server = dict(transport="streamable-http", url=config.get("tool_url", config["url"]) + "/mcp")
    agent = Agent(llm=llm, tools=get_default_tools(), mcp_config={"edge": server},
                  condenser=LLMSummarizingCondenser(llm=llm))
    # Without a consumer this SDK disables streaming. Discard deltas immediately.
    try:
        conversation = Conversation(agent=agent, workspace=home, visualizer=None, token_callbacks=[lambda _: None], **limits)
    except Exception:
        (home / "failure.code").write_text("session_setup")
        raise
    try:
        content = [TextContent(text=config["prompt"])]
        if image:
            url = f"data:{image['mimeType']};base64,{image['data']}"
            content.append(ImageContent(image_urls=[url]))
        mark(b"S" if os.getenv("ART_RESIDENT") else b"RS")
        conversation.send_message(Message(role="user", content=content))
        conversation.run()
        mark(b"D")
        status = conversation.state.execution_status.value
        if status != "finished":
            raise RuntimeError(status)
    finally:
        conversation.close()


if __name__ == "__main__":
    try:
        if os.getenv("ART_RESIDENT"):
            mark(b"R")
            for line in sys.stdin.buffer:
                openhands(json.loads(line))
                mark(b"C")
        else:
            path = Path.home() / "bridge.json"
            raw = path.read_text(encoding="utf-8")
            path.unlink()
            openhands(json.loads(raw))
    except Exception as exc:
        # Never persist raw SDK messages, which may contain credentials or prompts.
        code = "sdk_timeout" if isinstance(exc, TimeoutError) else "openhands_error"
        failure = Path.home() / "failure.code"
        if not failure.exists():
            failure.write_text(code)
        raise
