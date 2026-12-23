"""Configuration for native agents using the task-scoped MCP endpoint."""
import json
from pathlib import Path

CLAW_TOOL_ITERATIONS = 999
DSH_PROFILE = "sdk-minimal"


def dsh_settings(protocol="openai"):
    # The SDK sees the lab gateway URL, so it cannot infer the upstream dialect.
    dialect = {"openai": "openai", "deepseek": "deepseek", "bigmodel": "zai"}[protocol]
    return dict(profile=DSH_PROFILE, reasoning_effort="high", thinking_format=dialect)


def dsh(source, home, cfg, env):
    # Linux DSH probes libc via process.report.getReport() while MCP sockets are open.
    # Skip synchronous reverse DNS in the diagnostic report, including in the SDK child.
    env.update(NODE_OPTIONS="--report-exclude-network", DSH_HOME=str(home / ".dsh"), ART_LOCAL_KEY="local")
    patch = home / "profile.yml"
    settings = cfg["dsh"]
    effort = settings["reasoning_effort"]
    dialect = settings["thinking_format"]
    compat = dict(thinkingFormat=dialect, supportsReasoningEffort=True)
    if dialect == "deepseek":
        compat["requiresReasoningContentOnAssistantMessages"] = True
    provider = dict(
        apiKeyEnv="ART_LOCAL_KEY", api="openai-completions", baseURL=cfg["url"] + "/v1",
        retryPolicy=dict(mode="normal", maxRetries=0), reasoning=effort, compat=compat,
        models=[dict(id=cfg["model"], reasoningEfforts={effort: effort})],
    )
    if budget := cfg.get("comparison"):
        provider["models"][0].update(contextWindow=budget["context_window"], maxTokens=budget["max_output_tokens"])
    if cfg.get("image") or cfg.get("current_frame"):
        provider["models"][0]["input"] = ["text", "image"]
    # Keep the native session, agent loop and compaction. Only expose the lab MCP endpoint.
    profile = [dict(id=plugin, disabled=True) for plugin in (
        "llm-deepseek", "tool-fs", "persistent-bash", "persistent-pwsh", "terminal-bash", "terminal-pwsh", "pty",
    )]
    profile.append(dict(insert=[
        dict(id="llm-pi-ai", name="@deepseek-ai/dsh-llm-pi-ai", config=dict(providers=dict(edge=provider))),
        dict(id="edge-tools", name="@deepseek-ai/dsh-mcp-client",
             config=dict(serverName="edge", transport="streamable-http", url=cfg.get("tool_url", cfg["url"]) + "/mcp")),
    ]))
    patch.write_text(json.dumps(profile))
    return ["node", Path(__file__).with_name("dsh.mjs"), source, DSH_PROFILE]


def zero(source, home, cfg, env):
    config = home / ".zeroclaw"
    config.mkdir()
    env["ZEROCLAW_CONFIG_DIR"] = str(config)
    budget = cfg.get("comparison", {})
    window = budget.get("context_window", cfg.get("context_window"))
    if window is not None and (type(window) is not int or window < 1):
        raise ValueError("Invalid ZeroClaw context_window")
    context = f"context_window = {window}" if window is not None else ""
    if budget:
        context += f'\nmax_tokens = {budget["max_output_tokens"]}\ntemperature = {float(budget["temperature"])}'
    (config / "config.toml").write_text(f"""schema_version = 4
[providers.models.custom.edge]
api_key = "local"
uri = "{cfg['url']}/v1"
model = {json.dumps(cfg['model'])}
native_tools = true
vision = {str(bool(cfg.get("image") or cfg.get("current_frame"))).lower()}
tool_result_image_policy = "relocate"
{context}

[agents.edge]
enabled = true
model_provider = "custom.edge"
risk_profile = "edge"
runtime_profile = "edge"
mcp_bundles = ["edge"]

[runtime_profiles.edge]
max_tool_iterations = {budget.get("max_tool_iterations", CLAW_TOOL_ITERATIONS)}

[runtime_profiles.edge.context_compression]
enabled = true

[risk_profiles.edge]
allowed_tools = ["edge__workload"]
auto_approve = ["edge__workload"]

[[mcp.servers]]
name = "edge"
transport = "http"
url = "{cfg.get('tool_url', cfg['url'])}/mcp"

[mcp_bundles.edge]
servers = ["edge"]
""")
    # The single-message CLI has no delta channel. The REPL does.
    return [source / "target/release/zeroclaw", "agent", "-a", "edge"]


def pico(source, home, cfg, env):
    import secrets
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_hex(24)
    config = home / ".picoclaw"
    config.mkdir()
    env["PICOCLAW_HOME"] = str(config)
    stream = dict(enabled=True)
    channel = dict(enabled=True, type="pico", settings=dict(token=token, streaming=stream))
    # The gateway hides the provider hostname. PicoClaw needs the native DeepSeek
    # protocol to replay reasoning_content across tool rounds.
    protocol = "deepseek" if cfg.get("provider_protocol") == "deepseek" else "openai"
    model = dict(model_name="edge", model=protocol + "/" + cfg["model"], api_keys=["local"],
                 api_base=cfg["url"] + "/v1", streaming=stream)
    server = dict(enabled=True, type="http", url=cfg.get("tool_url", cfg["url"]) + "/mcp", deferred=False)
    settings = dict(version=3, model_list=[model], channel_list=dict(pico=channel),
                    agents=dict(defaults=dict(model_name="edge", provider=protocol,
                                              max_tool_iterations=CLAW_TOOL_ITERATIONS, workspace=str(home / "workspace"))),
                    gateway=dict(host="127.0.0.1", port=port), heartbeat=dict(enabled=False),
                    tools=dict(exec=dict(enabled=False), mcp=dict(enabled=True, servers=dict(edge=server))))
    if budget := cfg.get("comparison"):
        settings["agents"]["defaults"].update(
            max_tokens=budget["max_output_tokens"], context_window=budget["context_window"],
            max_tool_iterations=budget["max_tool_iterations"], temperature=budget["temperature"],
        )
    if "tool_url" in cfg:
        # The edge profile disables file access. Keep large SimuHome results
        # inline so the model receives the observation and its receipt.
        settings["tools"]["mcp"]["max_inline_text_chars"] = 65536
        for name in ("append_file", "cron", "edit_file", "find_skills", "install_skill", "list_dir",
                     "load_image", "message", "read_file", "send_file", "spawn", "subagent",
                     "web", "web_fetch", "write_file"):
            settings["tools"][name] = dict(enabled=False)
    (config / "config.json").write_text(json.dumps(settings))
    (home / "client.json").write_text(json.dumps(dict(token=token, port=port, prompt=cfg["prompt"], image=cfg.get("image"))))
    return [source / "build/picoclaw-linux-amd64", "gateway", "--host", "127.0.0.1"]
