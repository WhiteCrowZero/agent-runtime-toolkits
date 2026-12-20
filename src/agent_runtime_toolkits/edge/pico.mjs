// Run in the observer's group. The measured Go gateway owns the model and tools.
import {readFileSync, writeFileSync, existsSync} from "node:fs";
import {setTimeout as sleep} from "node:timers/promises";
const {token, port, prompt} = JSON.parse(readFileSync("client.json", "utf8"));
const marks = [];
const mark = type => marks.push({type, source: "driver", mono_ns: Number(process.hrtime.bigint())});
for (;;) {
    try {
        if ((await fetch(`http://127.0.0.1:${port}/health`)).ok) break;
    } catch {}
    await sleep(100);
}
mark("ready");
if (existsSync("gate")) {
    writeFileSync("ready", "");
    readFileSync("gate");
}
const ws = new WebSocket(`ws://127.0.0.1:${port}/pico/ws?session_id=edge`, "token." + token);
ws.onopen = () => { mark("input"); ws.send(JSON.stringify({type: "message.send", session_id: "edge", payload: {content: prompt}})); };
ws.onmessage = event => {
    const msg = JSON.parse(event.data);
    if (marks.length === 2) mark("first_channel_message");
    if (msg.type === "error") process.exit(1);
    if (msg.payload?.usage && msg.payload?.content) {
        mark("channel_result");
        writeFileSync("milestones.json", JSON.stringify(marks));
        process.exit(0);
    }
};
ws.onclose = ws.onerror = () => process.exit(1);
