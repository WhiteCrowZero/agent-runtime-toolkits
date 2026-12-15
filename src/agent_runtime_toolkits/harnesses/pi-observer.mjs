// Same boundary and snapshot protocol as collectors/boundaries.py. On Linux,
// libuv hrtime and Python monotonic_ns both use CLOCK_MONOTONIC.
import { randomUUID } from "node:crypto";
import { appendFileSync, existsSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const now = () => Number(process.hrtime.bigint());
const bytes = value => Buffer.byteLength(typeof value === "string" ? value : JSON.stringify(value));

function emit(record) {
    try {
        appendFileSync(process.env.ART_BOUNDARIES, JSON.stringify(record) + "\n");
    } catch {
        // Let the runner report missing evidence without changing the agent's result.
    }
}

async function snapshot() {
    const dir = process.env.ART_TOOL_SNAPSHOTS;
    const id = randomUUID().replaceAll("-", "");
    const path = join(dir, "pending", id + ".request");
    try {
        writeFileSync(path, "", { flag: "wx" });
        const deadline = now() + 100_000_000;
        while (now() < deadline) {
            if (existsSync(join(dir, id + ".json"))) return id + ".json";
            await sleep(1);
        }
        unlinkSync(path);
    } catch {
        // Missing sampler or late response.
    }
    return null;
}

function contextSize(messages) {
    const counts = {}, sizes = {};
    for (const item of messages) {
        const role = ["system", "developer", "user", "assistant", "tool"].includes(item.role)
            ? item.role : "other";
        counts[role] = (counts[role] ?? 0) + 1;
        sizes[role] = (sizes[role] ?? 0) + bytes(item);
    }
    return {
        message_count: messages.length, message_count_by_role: counts, message_bytes_by_role: sizes,
        context_bytes: Object.values(sizes).reduce((a, b) => a + b, 0) + 2 + Math.max(0, messages.length - 1),
        encoding: "compact_json_utf8", scope: "prepared_messages",
    };
}

export class Observer {
    turn = 0;
    cost = 0;
    executions = 0;

    start(phase, parent = null, fields = {}) {
        if (!process.env.ART_BOUNDARIES) return null;
        const id = randomUUID().replaceAll("-", "");
        emit({ event_id: id, phase, source: "harness_plugin", parent_event_id: parent,
            turn_id: this.turn || null, request_id: this.turn ? this.turn + ".1" : null,
            start_ns: now(), ...fields });
        return id;
    }

    end(id, fields = {}) {
        if (!id) return;
        emit({ event_id: id, end_ns: now(), status: "ok", ...fields });
    }

    payload(payload, model) {
        if (!process.env.ART_BOUNDARIES) return payload;
        const context = this.start("context_measure", this.modelTurn);
        const messages = payload.messages ?? payload.input;
        const size = statSync(join(process.env.HOME, "session.jsonl"), { throwIfNoEntry: false })?.size;
        this.end(context, Array.isArray(messages)
            ? { ...contextSize(messages), tool_definition_bytes: bytes(payload.tools ?? []), trajectory_bytes_at_request: size ?? null }
            : { status: "unavailable" });
        this.first = null;
        this.requestStart = now();
        this.request = this.start("model_request", this.modelTurn, { model, attempt: 1 });
        return payload;
    }

    // Agent listeners are awaited. The adapter selects sequential tools and disables retries.
    async onEvent(event) {
        const msg = event.message;
        if (!process.env.ART_BOUNDARIES) {
            if (event.type === "turn_start") this.turn++;
            if (event.type === "message_end" && msg.role === "assistant") {
                this.cost += msg.usage.cost.total;
                this.stopReason = msg.stopReason;
            }
            return;
        }
        if (event.type === "message_update" && this.request && !this.first) {
            const delta = event.assistantMessageEvent;
            if (["text_delta", "thinking_delta", "toolcall_delta"].includes(delta?.type) && delta.delta) {
                this.first = { type: delta.type, delay: now() - this.requestStart };
            }
        } else if (event.type === "turn_start") {
            this.turn++;
            this.modelTurn = this.start("model_turn");
            this.request = null;
        } else if (event.type === "message_end" && msg.role === "assistant") {
            const usage = msg.usage;
            const status = ["error", "aborted"].includes(msg.stopReason) ? "error" : "ok";
            if (this.request) this.end(this.request, {
                first_content_ns: this.first?.delay ?? null, first_content_event: this.first?.type ?? null,
                usage_source: "pi_sdk", cache_source: "pi_sdk", status, response_id: msg.responseId, prompt_tokens: usage.input + usage.cacheRead + usage.cacheWrite,
                completion_tokens: usage.output, total_tokens: usage.totalTokens, cached_tokens: usage.cacheRead,
                reasoning_tokens: usage.reasoning, cost: usage.cost.total,
            });
            const calls = msg.content.filter(block => block.type === "toolCall").map(block => block.id);
            this.end(this.start("parse_actions", this.modelTurn), { tool_call_ids: calls });
            this.end(this.modelTurn, { status, cost: usage.cost.total, action_count: calls.length });
            this.cost += usage.cost.total;
            this.stopReason = msg.stopReason;
        } else if (event.type === "tool_execution_start") {
            const fields = { tool_call_id: event.toolCallId, tool: event.toolName };
            this.dispatch = this.start("tool_dispatch", null, fields);
            const start = now();
            this.before = await snapshot();
            this.beforeWait = now() - start;
            this.executions = 0;
            this.returncode = undefined;
            this.tool = this.start("tool_execute", this.dispatch, {
                ...fields, before: this.before, command_bytes: bytes(event.args?.command ?? event.args ?? {}),
            });
        } else if (event.type === "tool_execution_end") {
            const status = event.isError ? "error" : "ok";
            this.end(this.tool, { status, returncode: this.returncode, docker_exec_expected: this.executions });
            const start = now();
            const after = await snapshot();
            this.end(this.dispatch, { status, before: this.before, before_wait_ns: this.beforeWait,
                after, after_wait_ns: now() - start });
        } else if (event.type === "message_end" && msg.role === "toolResult") {
            this.end(this.start("format_observations"), { observations: [{
                tool_call_id: msg.toolCallId, observation_bytes: bytes(msg.content),
                placeholder: false, truncated: msg.details?.truncation?.truncated,
            }] });
        }
    }
}
