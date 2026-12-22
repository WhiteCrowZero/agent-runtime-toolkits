// Run in the observer's group. The measured Go gateway owns the model and tools.
import {readFileSync, writeFileSync, existsSync} from "node:fs";
import {setTimeout as sleep} from "node:timers/promises";
const {token, port, prompt, image} = JSON.parse(readFileSync("client.json", "utf8"));
const startup = setTimeout(() => process.exit(124), 60_000);
for (;;) {
    try {
        if ((await fetch(`http://127.0.0.1:${port}/health`)).ok) break;
    } catch {}
    await sleep(100);
}
clearTimeout(startup);
if (existsSync("gate")) {
    writeFileSync("ready", "");
    readFileSync("gate");
}
// Exclude the deliberate calibration wait. Heartbeats are not turn progress.
const idle = setTimeout(() => process.exit(124), 600_000);
const ws = new WebSocket(`ws://127.0.0.1:${port}/pico/ws?session_id=edge`, "token." + token);
ws.onopen = () => {
    const payload = {content: prompt};
    if (image) payload.media = [`data:${image.mimeType};base64,${image.data}`];
    ws.send(JSON.stringify({type: "message.send", session_id: "edge", payload}));
};
ws.onmessage = event => {
    const msg = JSON.parse(event.data);
    if (msg.session_id && msg.session_id !== "edge") return;
    if (msg.type === "error") process.exit(1);
    if (msg.type !== "message.create" && msg.type !== "message.update") return;
    const p = msg.payload;
    if (typeof p?.content !== "string" || !p.content.trim()) return;
    idle.refresh();
    if (p.thought || p.kind === "thought" || p.kind === "tool_calls" || p.tool_calls || p.placeholder) return;
    // Native turn failures arrive as channel text without usage, not a WS error.
    if (p.content.trimStart().startsWith("Error processing message:")) process.exit(1);
    // PicoClaw synthesizes this response locally, without a model usage record.
    if (p.content.trimStart().startsWith("I've reached `max_tool_iterations` without a final response.")) {
        process.exit(2);
    }
    // Non-streaming final replies can carry only the context window stats.
    if (p.usage || p.context_usage) process.exit(0);
};
ws.onclose = ws.onerror = () => process.exit(1);
