// Run via "node --import tsx" from the selected Pi source tree.
import { createHash } from "node:crypto";
import { execFileSync, spawn } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { pathToFileURL } from "node:url";
import { Observer } from "./pi-observer.mjs";

const [configPath, modelName, costLimit, task] = process.argv.slice(2);
const config = JSON.parse(readFileSync(configPath, "utf8"));
const runtime = dirname(configPath);
const budget = JSON.parse(costLimit);
const observer = new Observer();
const sdkImport = observer.start("sdk_import");
const source = resolve("packages/coding-agent/src");
// The SDK omits the CLI bootstrap, including its environment proxy support.
const { configureHttpDispatcher } = await import(pathToFileURL(join(source, "core/http-dispatcher.ts")));
configureHttpDispatcher();
const pi = await import(pathToFileURL(join(source, "index.ts")));
observer.end(sdkImport);

// Never propagate the provider key or toolkit control paths to Docker.
const dockerEnv = { PATH: process.env.PATH, HOME: runtime };
function startContainer() {
    const id = execFileSync("docker", [
        "run", "-d", ...config.dockerArgs, "--workdir", config.cwd, "--entrypoint", "sleep",
        config.image, String(config.timeout + 90),
    ], { env: dockerEnv, encoding: "utf8" }).trim();
    if (!/^[0-9a-f]{64}$/.test(id)) throw new Error("Invalid task container ID");
    return id;
}

function dockerTools(container) {
    function exec(args, { input, onData, signal } = {}) {
        observer.executions++;
        return new Promise((accept, reject) => {
            const child = spawn("docker", ["exec", "-i", "-w", config.cwd, container, ...args],
                { env: dockerEnv, signal });
            const output = [], errors = [];
            if (observer.steps) {
                const step = { argv: args, cwd: config.cwd, env: {}, output_mode: "split",
                    stdin_b64: input == null ? null : Buffer.from(input).toString("base64") };
                observer.steps.push(step);
                for (const name of ["stdout", "stderr"]) {
                    const hash = createHash("sha256");
                    step[name + "_bytes"] = 0;
                    child[name].on("data", chunk => {
                        step[name + "_bytes"] += chunk.length;
                        hash.update(chunk);
                    });
                    child.once("close", code => {
                        step[name + "_sha256"] = hash.digest("hex");
                        step.returncode = code;
                    });
                }
            }
            let size = 0;
            child.stdout.on("data", onData ?? (chunk => {
                size += chunk.length;
                if (size > 32 * 1024 * 1024) child.kill();
                else output.push(chunk);
            }));
            child.stderr.on("data", onData ?? (chunk => errors.push(chunk)));
            child.stdin.on("error", error => {
                if (error.code !== "EPIPE") reject(error);
            });
            child.on("error", reject);
            child.on("close", code => {
                observer.returncode = code;
                if (size > 32 * 1024 * 1024) return reject(new Error("File exceeds 32 MiB"));
                if (onData) return accept({ exitCode: code });
                if (code !== 0) return reject(new Error(Buffer.concat(errors).toString() || "Docker exec failed"));
                accept(Buffer.concat(output));
            });
            child.stdin.end(input);
        });
    }

    // Pi probes local path variants and realpath for its mutation queue. Give it
    // only synthetic names under a private, nonexistent root. Pass paths as argv.
    const root = join(runtime, "virtual");
    function remote(path) {
        if (!path.startsWith(root + "/")) throw new Error("Invalid virtual file path");
        return path.slice(root.length);
    }
    const operations = {
        // cat checks readability, and the write command creates parent directories.
        access: async () => {},
        mkdir: async () => {},
        readFile: path => exec(["cat", "--", remote(path)]),
        writeFile: (path, input) => exec(["sh", "-c", 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"',
            "pi-write", remote(path)], { input }),
    };
    const files = [pi.createReadToolDefinition, pi.createWriteToolDefinition, pi.createEditToolDefinition];
    const tools = files.map(create => {
        const tool = create(config.cwd, { operations });
        return {
            ...tool,
            execute(id, params, ...rest) {
                const path = join(root, resolve(config.cwd, params.path));
                // Only SDK-generated mutation messages contain our virtual absolute path.
                // Never rewrite file contents returned by read.
                return Promise.resolve(tool.execute(id, { ...params, path }, ...rest)).then(result => {
                    if (tool.name !== "read") {
                        for (const item of result.content ?? []) {
                            if (item.type === "text") item.text = item.text.replaceAll(path, remote(path));
                        }
                    }
                    return result;
                });
            },
        };
    });
    tools.push(pi.createBashToolDefinition(config.cwd, {
        exposeSessionEnvironment: false,
        operations: {
            exec(command, cwd, { signal, onData, timeout }) {
                const args = ["bash", "-c", command];
                if (timeout > 0) args.unshift("timeout", "-k", "2", String(timeout));
                return exec(args, { signal, onData });
            },
        },
    }));
    return tools;
}

async function run() {
    const init = observer.start("model_init");
    const modelRuntime = await pi.ModelRuntime.create({ modelsPath: configPath });
    const model = modelRuntime.getModel("toolkit", modelName);
    if (!model) throw new Error("Pi could not resolve model " + modelName);
    const settingsManager = pi.SettingsManager.inMemory({
        compaction: { enabled: false }, retry: { enabled: true, maxRetries: config.maxRetries, provider: { maxRetries: 0 } },
    });
    const resourceLoader = new pi.DefaultResourceLoader({
        cwd: runtime, agentDir: process.env.PI_CODING_AGENT_DIR, settingsManager,
        noExtensions: true, noSkills: true, noPromptTemplates: true, noThemes: true, noContextFiles: true,
    });
    await resourceLoader.reload();
    observer.end(init);

    const start = observer.start("container_start");
    const container = startContainer();
    observer.end(start);
    const waiting = observer.start("wait_for_sampler");
    while (!existsSync(config.ready)) await sleep(50);
    observer.end(waiting);

    const creating = observer.start("session_init");
    const customTools = dockerTools(container);
    const { session } = await pi.createAgentSession({
        cwd: config.cwd, modelRuntime, model, resourceLoader, settingsManager,
        sessionManager: pi.SessionManager.open(join(runtime, "session.jsonl"), runtime, config.cwd),
        tools: customTools.map(tool => tool.name), customTools,
    });
    observer.end(creating);
    try {
        const agent = session.agent;
        agent.toolExecution = "sequential";
        agent.onPayload = payload => {
            if (budget != null && observer.usageMissing) {
                throw new Error("Missing token usage for Pi budget enforcement");
            }
            if (payload.stream !== true) throw new Error("Pi requires streaming Chat Completions");
            return observer.payload({ ...payload, ...config.requestOptions }, modelName);
        };
        agent.onResponse = ({ headers }) => {
            if (headers["content-type"]?.split(";")[0].trim().toLowerCase() !== "text/event-stream") {
                throw new Error("Expected a streaming SSE response");
            }
        };
        session.subscribe(event => {
            if (event.type === "auto_retry_start") observer.retry(event.attempt);
        });
        agent.subscribe(event => observer.onEvent(event));
        let limited = false;
        agent.shouldStopAfterTurn = ({ toolResults }) => {
            limited = toolResults.length > 0 && ((config.stepLimit != null && observer.turn >= config.stepLimit)
                || (budget != null && observer.cost >= budget));
            return limited;
        };
        observer.end(observer.start("session_ready"));
        await session.prompt(task, { expandPromptTemplates: false });
        if (limited) return "LimitsExceeded";
        if (observer.stopReason !== "stop") {
            throw new Error(agent.state.errorMessage || "Unexpected Pi stop reason: " + observer.stopReason);
        }
        return "Completed";
    } finally {
        session.dispose();
    }
}

let status = "Error";
try {
    status = await run();
} catch (error) {
    console.error(error);
    process.exitCode = 1;
} finally {
    observer.finishTurn();
    writeFileSync(join(runtime, "exit.json"), JSON.stringify({
        status, stopReason: observer.stopReason, turns: observer.turn, cost: observer.cost,
        attempts: observer.requests, usageMissing: observer.usageMissing,
        limit: status === "LimitsExceeded" ? (budget != null && observer.cost >= budget ? "cost" : "steps") : null,
    }));
}
