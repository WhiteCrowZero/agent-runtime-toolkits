// Only the remote C meter supplies this pipe. Never send prompt or output content.
import {readFileSync, unlinkSync, writeSync} from "node:fs";
import {join} from "node:path";

export function readLaunchConfig(home) {
    const path = join(home, "bridge.json");
    const raw = readFileSync(path, "utf8");
    unlinkSync(path);
    return JSON.parse(raw);
}

export function phaseMark(event) {
    if (process.env.ART_PHASE_FD) writeSync(Number(process.env.ART_PHASE_FD), event);
}

// A separate descriptor carries phase events. SDK stdout never becomes control data.
export async function* tasks(initial) {
    if (!process.env.ART_RESIDENT) {
        yield initial;
        return;
    }
    const {createInterface} = await import("node:readline");
    const input = createInterface({input: process.stdin, terminal: false});
    phaseMark("R");
    for await (const line of input) {
        yield JSON.parse(line);
        phaseMark("C");
    }
}
