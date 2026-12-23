// Only the remote C meter supplies this pipe. Never send prompt or output content.
import {writeSync} from "node:fs";

export function phaseMark(event) {
    if (process.env.ART_PHASE_FD) writeSync(Number(process.env.ART_PHASE_FD), event);
}
