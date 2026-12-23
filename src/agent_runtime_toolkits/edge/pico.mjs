// Run in the observer's group. The measured Go gateway owns the model and tools.
import {phaseMark, tasks} from "./phase.mjs";
import {readFileSync, writeFileSync, existsSync} from "node:fs";
import {readFile} from "node:fs/promises";
import {setTimeout as sleep} from "node:timers/promises";
const {token, port, prompt, image} = JSON.parse(readFileSync("client.json", "utf8"));
function fail(code, status = 1) {
    writeFileSync("failure.code", code);
    process.exit(status);
}
const startup = setTimeout(() => fail("startup_timeout", 124), 60_000);
for (;;) {
    try {
        if ((await fetch(`http://127.0.0.1:${port}/health`)).ok) break;
    } catch {}
    await sleep(100);
}
clearTimeout(startup);
for await (const task of tasks({prompt, image})) {
    const {prompt: content, image: frame, session_id: session = "edge"} = task;
    await turn(content, frame, session);
}

async function turn(prompt, image, session) {
    const {promise, resolve: finish} = Promise.withResolvers();
    const idle = process.env.ART_REMOTE_IDLE ? null : setTimeout(() => fail("idle_timeout", 124), 600_000);
    const ws = new WebSocket(`ws://127.0.0.1:${port}/pico/ws?session_id=${session}`, "token." + token);
    ws.onopen = async () => {
        if (!process.env.ART_RESIDENT) phaseMark("R");
        if (existsSync("gate")) {
            writeFileSync("ready", "");
            await readFile("gate");
        }
        const payload = {content: prompt};
        if (image) payload.media = [`data:${image.mimeType};base64,${image.data}`];
        phaseMark("S");
        ws.send(JSON.stringify({type: "message.send", session_id: session, payload}));
    };
    ws.onmessage = event => {
        const msg = JSON.parse(event.data);
        if (msg.session_id && msg.session_id !== session) return;
        if (msg.type === "error") fail("channel_error");
        if (msg.type !== "message.create" && msg.type !== "message.update") return;
        const p = msg.payload;
        if (typeof p?.content !== "string" || !p.content.trim()) return;
        idle?.refresh();
        if (p.thought || p.kind === "thought" || p.kind === "tool_calls" || p.tool_calls || p.placeholder) return;
        // Native turn failures arrive as channel text without usage, not a WS error.
        if (p.content.trimStart().startsWith("Error processing message:")) fail("turn_error");
        // PicoClaw synthesizes this response locally, without a model usage record.
        if (p.content.trimStart().startsWith("I've reached `max_tool_iterations` without a final response.")) {
            fail("iteration_limit", 2);
        }
        // Non-streaming final replies can carry only the context window stats.
        if (p.usage || p.context_usage) {
            phaseMark("D");
            if (!process.env.ART_RESIDENT) process.exit(0);
            ws.onmessage = null;
            ws.onclose = finish;
            ws.close();
        }
    };
    ws.onclose = ws.onerror = () => fail("channel_error");
    await promise;
}
