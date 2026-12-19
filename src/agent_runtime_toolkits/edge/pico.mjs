// Run in the observer's group. The measured Go gateway owns the model and tools.
import {readFileSync} from "node:fs";
import {setTimeout as sleep} from "node:timers/promises";
const {token, port, prompt} = JSON.parse(readFileSync("client.json", "utf8"));
for (;;) {
    try {
        if ((await fetch(`http://127.0.0.1:${port}/health`)).ok) break;
    } catch {}
    await sleep(100);
}
const ws = new WebSocket(`ws://127.0.0.1:${port}/pico/ws?session_id=edge`, "token." + token);
ws.onopen = () => ws.send(JSON.stringify({type: "message.send", session_id: "edge", payload: {content: prompt}}));
ws.onmessage = event => {
    const msg = JSON.parse(event.data);
    console.log(msg.type, Object.keys(msg.payload ?? {}));
    if (msg.type === "error") process.exit(1);
    if (msg.payload?.usage && msg.payload?.content) process.exit(0);
};
ws.onclose = ws.onerror = () => process.exit(1);
