import {readFileSync, writeFileSync} from "node:fs";
import {resolve, join} from "node:path";

const home = process.env.HOME;
const cfg = JSON.parse(readFileSync(join(home, "bridge.json"), "utf8"));
const sdk = await import(resolve("packages/coding-agent/src/index.ts"));
const events = [];
const traces = [];
const enabled = cfg.native_events && cfg.native_events !== "default";
let lost = 0;
function mark(type, fields = {}) {
    if (!enabled) return;
    if (events.length >= 2048) { lost++; return; }
    events.push({type, mono_ns: Number(process.hrtime.bigint()), utc_ms: Date.now(), ...fields});
}
const workload = {
    name: "workload", label: "Workload", description: cfg.description, parameters: cfg.schema,
    async execute(id, args) {
        mark("tool_send", {id});
        const response = await fetch(cfg.tool_url ? cfg.tool_url + "/v1/tools/call" : cfg.url + "/tool", { redirect: "error",
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({action: args.action, id})
        });
        if (!response.ok) throw new Error("Workload bridge failed");
        const text = await response.text();
        mark("tool_receive", {id});
        return {content: [{type: "text", text}], details: {}};
    },
};

async function pi() {
    const modelsPath = join(home, "models.json");
    const provider = {baseUrl: cfg.url + "/v1", api: "openai-completions", apiKey: "$ART_PI_KEY",
        compat: {supportsStore: false, supportsDeveloperRole: false, supportsUsageInStreaming: true},
        models: [{id: cfg.model}]};
    writeFileSync(modelsPath, JSON.stringify({providers: {toolkit: provider}}));
    const modelRuntime = await sdk.ModelRuntime.create({modelsPath});
    const model = modelRuntime.getModel("toolkit", cfg.model);
    if (!model) throw new Error("Unknown Pi model");
    const settingsManager = sdk.SettingsManager.inMemory({
        compaction: {enabled: true}, retry: {enabled: false, provider: {maxRetries: 0}},
    });
    const resourceLoader = new sdk.DefaultResourceLoader({
        cwd: home, agentDir: process.env.PI_CODING_AGENT_DIR, settingsManager,
        noExtensions: true, noSkills: true, noPromptTemplates: true, noThemes: true, noContextFiles: true,
    });
    await resourceLoader.reload();
    return sdk.createAgentSession({cwd: home, modelRuntime, model, resourceLoader, settingsManager,
        sessionManager: sdk.SessionManager.open(join(home, "session.jsonl"), home, home),
        tools: ["workload"], customTools: [workload]});
}

async function omp() {
    const settings = sdk.Settings.isolated({"compaction.enabled": true, "retry.maxRetries": 0});
    const authStorage = await sdk.discoverAuthStorage();
    const modelRegistry = new sdk.ModelRegistry(authStorage);
    const template = modelRegistry.find("openai", "gpt-4o");
    if (!template) throw new Error("Missing Chat Completions model metadata");
    const model = {...template, id: cfg.model, name: cfg.model, api: "openai-completions",
        baseUrl: cfg.url + "/v1"};
    return sdk.createAgentSession({cwd: home, model, authStorage, modelRegistry, settings,
        skipPythonPreflight: true, disableExtensionDiscovery: true, restrictToolNames: true,
        toolNames: ["workload"], allowRestrictedCustomTools: true, customTools: [workload]});
}

const {session} = await (process.argv[2] === "pi" ? pi() : omp());
if (enabled) {
    let first = false;
    session.requests?.subscribe(trace => {
        if (traces.length < 512) traces.push(trace);
        mark("request_start", {id: trace.id});
    });
    session.subscribe(event => {
        if (event.type === "message_start") first = false;
        if (event.type === "message_update") {
            const delta = event.assistantMessageEvent;
            if (!first && delta && ((delta.type === "text_delta" && delta.delta) ||
                (delta.type === "toolcall_delta" && delta.delta))) {
                first = true;
                mark("first_delta", {kind: delta.type});
            }
        } else if (/^(turn_|message_|tool_execution_|auto_retry_|auto_compaction_)/.test(event.type)) {
            mark(event.type, {id: event.toolCallId});
        }
    });
    mark("ready");
}
try {
    await session.prompt(cfg.prompt);
    const last = session.state.messages.at(-1);
    if (last?.stopReason === "error" || last?.stopReason === "aborted") {
        throw new Error(last.errorMessage || last.stopReason);
    }
} finally {
    if (enabled) {
        for (const t of traces) {
            events.push({type: "request_summary", id: t.id, startedAt: t.startedAt,
                headersAt: t.response?.at, firstFrameAt: t.firstFrameAt, lastFrameAt: t.lastFrameAt,
                endedAt: t.endedAt, frames: t.frames, retries: t.retries.length});
        }
        events.push({type: "drops", count: lost});
        writeFileSync(join(home, "milestones.json"), JSON.stringify(events));
    }
    await session.dispose();
}
