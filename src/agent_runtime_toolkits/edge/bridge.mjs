import {readFileSync, writeFileSync} from "node:fs";
import {resolve, join} from "node:path";

const home = process.env.HOME;
const cfg = JSON.parse(readFileSync(join(home, "bridge.json"), "utf8"));
const sdk = await import(resolve("packages/coding-agent/src/index.ts"));
const workload = {
    name: "workload", label: "Workload", description: cfg.description, parameters: cfg.schema,
    async execute(id, args) {
        const response = await fetch(cfg.url + "/tool", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({action: args.action, id})
        });
        if (!response.ok) throw new Error("Workload bridge failed");
        return {content: [{type: "text", text: await response.text()}], details: {}};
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
try {
    await session.prompt(cfg.prompt);
    const last = session.state.messages.at(-1);
    if (last?.stopReason === "error" || last?.stopReason === "aborted") {
        throw new Error(last.errorMessage || last.stopReason);
    }
} finally {
    await session.dispose();
}
