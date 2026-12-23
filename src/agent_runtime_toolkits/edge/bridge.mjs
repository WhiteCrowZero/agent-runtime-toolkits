import {phaseMark, tasks} from "./phase.mjs";
import {readFileSync, writeFileSync} from "node:fs";
import {resolve, join} from "node:path";

const home = process.env.HOME;
let cfg = JSON.parse(readFileSync(join(home, "bridge.json"), "utf8"));
const limits = cfg.comparison ? {
    contextWindow: cfg.comparison.context_window, maxTokens: cfg.comparison.max_output_tokens,
} : {};
let sdk, phase = "sdk_import";
let endpoint;

// Pi has no native MCP client. Only the lab's stateless HTTP transport is needed.
async function rpc(method, params, id) {
    const response = await fetch(endpoint, {
        redirect: "error", method: "POST",
        headers: {"Content-Type": "application/json", Accept: "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18"},
        body: JSON.stringify({jsonrpc: "2.0", method, params, id}),
    });
    if (!response.ok) throw new Error("MCP request failed");
    if (id === undefined) return;
    const reply = await response.json();
    if (reply.id !== id || reply.error) throw new Error("Invalid MCP response");
    return reply.result;
}

async function pi() {
    await rpc("initialize", {protocolVersion: "2025-06-18", capabilities: {},
        clientInfo: {name: "art-pi", version: "1"}}, 1);
    await rpc("notifications/initialized", {});
    const {tools} = await rpc("tools/list", {}, 2);
    const spec = tools.find(t => t.name === "workload");
    const workload = {
        name: spec.name, label: "Workload", description: spec.description, parameters: spec.inputSchema,
        async execute(id, args) {
            const {content} = await rpc("tools/call", {name: spec.name, arguments: args}, id);
            return {content, details: {}};
        },
    };
    phase = "session_setup";
    const modelsPath = join(home, "models.json");
    const provider = {baseUrl: cfg.url + "/v1", api: "openai-completions", apiKey: "$ART_PI_KEY",
        compat: {supportsStore: false, supportsDeveloperRole: false, supportsUsageInStreaming: true},
        models: [{id: cfg.model, ...limits, input: (cfg.image || cfg.current_frame) ? ["text", "image"] : ["text"]}]};
    if (cfg.comparison && cfg.provider_protocol === "deepseek") {
        provider.compat.requiresReasoningContentOnAssistantMessages = true;
    }
    writeFileSync(modelsPath, JSON.stringify({providers: {toolkit: provider}}));
    const modelRuntime = await sdk.ModelRuntime.create({modelsPath});
    const model = modelRuntime.getModel("toolkit", cfg.model);
    if (!model) throw new Error("Unknown Pi model");
    const settingsManager = sdk.SettingsManager.inMemory({
        compaction: {enabled: true}, retry: {enabled: false, provider: {maxRetries: 0}},
    });
    const resourceLoader = new sdk.DefaultResourceLoader({
        cwd: home, agentDir: process.env.PI_CODING_AGENT_DIR, settingsManager,
        noPromptTemplates: true, noThemes: true, noContextFiles: true,
    });
    await resourceLoader.reload();
    const result = await sdk.createAgentSession({cwd: home, modelRuntime, model, resourceLoader, settingsManager,
        sessionManager: sdk.SessionManager.inMemory(),
        customTools: [workload]});
    // Pi registers additional built-ins (grep, find, ls) as inactive by default.
    result.session.setActiveToolsByName(result.session.getAllTools().map(tool => tool.name));
    return result;
}

async function omp(manager) {
    // Zero waits for initial discovery instead of returning a partial UI snapshot
    // after 250 ms. The native MCP connection deadline still applies.
    const {tools, errors} = await manager.connectServers({edge: {type: "http", url: endpoint}}, {}, undefined, 0);
    phase = "mcp_connection";
    if (errors.has("edge")) throw new Error("MCP connection failed");
    const workload = tools.find(t => t.name.endsWith("workload"));
    phase = "missing_workload";
    if (!workload) throw new Error("Missing MCP workload tool");
    phase = "session_setup";
    // Keep workload callable by name alongside Bash. The default command
    // transport otherwise mounts MCP tools inside Bash and hides their schemas.
    const settings = sdk.Settings.isolated({
        "compaction.enabled": true, "retry.maxRetries": 0, "tools.commands": false,
    });
    const authStorage = await sdk.discoverAuthStorage();
    const modelRegistry = new sdk.ModelRegistry(authStorage);
    const template = modelRegistry.find("openai", "gpt-4o");
    if (!template) throw new Error("Missing Chat Completions model metadata");
    const model = {...template, ...limits, id: cfg.model, name: cfg.model, api: "openai-completions",
        baseUrl: cfg.url + "/v1"};
    if (cfg.provider_protocol === "deepseek") {
        model.compat = {...template.compat, reasoningContentField: "reasoning_content",
            requiresReasoningContentForToolCalls: true, requiresReasoningContentForAllAssistantTurns: true,
            allowsSyntheticReasoningContentForToolCalls: false, filterReasoningHistory: false};
    }
    return sdk.createAgentSession({cwd: home, model, authStorage, modelRegistry, settings,
        autoApprove: true, customTools: [workload]});
}

sdk = await import(resolve("packages/coding-agent/src/index.ts"));
for await (const task of tasks(cfg)) {
    cfg = task;
    endpoint = (cfg.tool_url ?? cfg.url) + "/mcp";
    let manager, session;
    try {
        phase = "mcp_discovery";
        if (process.argv[2] === "pi") {
            ({session} = await pi());
        } else {
            const {MCPManager} = await import(resolve("packages/coding-agent/src/mcp/index.ts"));
            manager = new MCPManager(home);
            ({session} = await omp(manager));
        }
        if (cfg.comparison && (session.state.model.contextWindow !== limits.contextWindow ||
                session.state.model.maxTokens !== limits.maxTokens)) {
            throw new Error("Controlled model budget mismatch");
        }
        phase = "agent_run";
        phaseMark(process.env.ART_RESIDENT ? "S" : "RS");
        await session.prompt(cfg.prompt, cfg.image ? {images: [cfg.image]} : {});
        phaseMark("D");
        const last = session.state.messages.at(-1);
        if (last?.stopReason === "error" || last?.stopReason === "aborted") {
            throw new Error(last.errorMessage || last.stopReason);
        }
    } catch (error) {
        writeFileSync(join(home, "failure.code"), phase);
        throw error;
    } finally {
        await session?.dispose();
        await manager?.disconnectAll();
    }
}
