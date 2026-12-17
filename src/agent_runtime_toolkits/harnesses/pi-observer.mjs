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
        const deadline = now() + Number(process.env.ART_SNAPSHOT_WAIT_MS ?? 100) * 1e6;
        while (now() < deadline) {
            if (existsSync(join(dir, id + ".json"))) return id + ".json";
            await sleep(1);
        }
        try { unlinkSync(path); } catch (error) {
            if (error.code !== "ENOENT") throw error;
        }
        if (existsSync(join(dir, id + ".json"))) return id + ".json";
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
        _tool_inputs: messages.filter(m => m.role === "tool" && m.tool_call_id && m.content != null)
            .map(m => [m.tool_call_id, bytes(m.content)]),
        context_bytes: Object.values(sizes).reduce((a, b) => a + b, 0) + 2 + Math.max(0, messages.length - 1),
        encoding: "compact_json_utf8", scope: "prepared_messages",
    };
}

function residentBytes() {
    try {
        return process.memoryUsage.rss();
    } catch {
        return null;
    }
}

function counters() {
    const r = process.resourceUsage();
    return { user_cpu_us: r.userCPUTime, system_cpu_us: r.systemCPUTime,
        minor_faults: r.minorPageFault, major_faults: r.majorPageFault,
        voluntary_switches: r.voluntaryContextSwitches, involuntary_switches: r.involuntaryContextSwitches };
}

export class Observer {
    initial = new Map();
    turn = 0;
    cost = 0;
    requests = 0;
    attempt = 1;
    usageMissing = false;
    executions = 0;

    retry(attempt) {
        this.nextAttempt = attempt + 1;
    }

    finishTurn() {
        if (this.modelTurn && this.turnResult) this.end(this.modelTurn, this.turnResult);
        this.modelTurn = this.turnResult = null;
    }

    start(phase, parent = null, fields = {}) {
        if (!process.env.ART_BOUNDARIES) return null;
        const id = randomUUID().replaceAll("-", "");
        const rss = residentBytes();
        this.initial.set(id, counters());
        emit({ event_id: id, phase, source: "harness_plugin", parent_event_id: parent,
            turn_id: this.turn || null, request_id: this.turn ? this.turn + "." + this.attempt : null,
            start_ns: now(), process_rss_start_bytes: rss, ...fields });
        return id;
    }

    end(id, fields = {}) {
        if (!id) return;
        const end_ns = now(), delta = counters(), initial = this.initial.get(id);
        if (!initial) return;
        for (const key of Object.keys(delta)) delta[key] -= initial[key];
        this.initial.delete(id);
        emit({ event_id: id, end_ns, process_delta: delta, process_rss_end_bytes: residentBytes(), status: "ok", ...fields });
    }

    payload(payload, model) {
        this.requests++;
        if (!process.env.ART_BOUNDARIES) return payload;
        const context = this.start("context_measure", this.modelTurn);
        const messages = payload.messages ?? payload.input;
        const size = statSync(join(process.env.HOME, "session.jsonl"), { throwIfNoEntry: false })?.size;
        this.end(context, Array.isArray(messages)
            ? { ...contextSize(messages), tool_definition_bytes: bytes(payload.tools ?? []), trajectory_bytes_at_request: size ?? null }
            : { status: "unavailable" });
        this.first = this.progress = null;
        this.requestStart = now();
        this.request = this.start("model_request", this.modelTurn, {
            model, attempt: this.attempt, streaming: true,
            max_output_tokens: payload.max_tokens ?? payload.max_completion_tokens,
        });
        return payload;
    }

    // The SDK emits another turn_start when retrying the same logical request.
    async onEvent(event) {
        const msg = event.message;
        if (event.type === "turn_start") {
            this.attempt = this.nextAttempt ?? 1;
            this.nextAttempt = null;
            if (this.attempt === 1) {
                this.turn++;
                this.modelTurn = this.start("model_turn");
            }
            this.request = null;
        }
        if (event.type === "message_end" && msg.role === "assistant") {
            if (!msg.usage.totalTokens && !["error", "aborted"].includes(msg.stopReason)) this.usageMissing = true;
            this.cost += msg.usage.cost.total;
            this.stopReason = msg.stopReason;
        }
        if (!process.env.ART_BOUNDARIES) return;
        if (event.type === "message_update" && this.request) {
            const delta = event.assistantMessageEvent;
            if (["text_delta", "thinking_delta", "toolcall_delta"].includes(delta?.type) && delta.delta) {
                const elapsed = now() - this.requestStart;
                this.progress = elapsed;
                if (!this.first || elapsed - this.saved >= 1e9) {
                    this.first ??= { type: delta.type, delay: elapsed };
                    this.saved = elapsed;
                    emit({ event_id: this.request, first_content_ns: this.first.delay,
                        first_content_event: this.first.type, last_content_ns: elapsed });
                }
            }
        } else if (event.type === "message_end" && msg.role === "assistant") {
            const usage = msg.usage;
            const status = ["error", "aborted"].includes(msg.stopReason) ? "error" : "ok";
            if (this.request) this.end(this.request, {
                first_content_ns: this.first?.delay ?? null, first_content_event: this.first?.type ?? null,
                last_content_ns: this.progress, stop_reason: msg.stopReason,
                usage_source: "pi_sdk", cache_source: "pi_sdk", status, response_id: msg.responseId, prompt_tokens: usage.input + usage.cacheRead + usage.cacheWrite,
                completion_tokens: usage.output, total_tokens: usage.totalTokens, cached_tokens: usage.cacheRead,
                cache_write_tokens: usage.cacheWrite, usage_semantics: "sdk_normalized",
                reasoning_tokens: usage.reasoning,
            });
            const calls = msg.content.filter(block => block.type === "toolCall").map(block => block.id);
            this.end(this.start("parse_actions", this.modelTurn), { tool_call_ids: calls });
            this.turnResult = { status, cost: usage.cost.total, action_count: calls.length,
                request_id: this.turn + "." + this.attempt };
            if (status === "ok") this.finishTurn();
        } else if (event.type === "tool_execution_start") {
            const fields = { tool_call_id: event.toolCallId, tool: event.toolName };
            this.dispatch = this.start("tool_dispatch", null, fields);
            const start = now();
            this.before = await snapshot();
            this.beforeWait = now() - start;
            this.executions = 0;
            this.steps = [];
            this.returncode = undefined;
            this.tool = this.start("tool_execute", this.dispatch, {
                ...fields, before: this.before, command_bytes: event.args?.command == null ? null : bytes(event.args.command),
                argument_bytes: bytes(event.args ?? {}),
            });
        } else if (event.type === "tool_execution_end") {
            const status = event.isError ? "error" : "ok";
            this.end(this.tool, { status, returncode: this.returncode, docker_exec_expected: this.executions,
                exec_steps: this.steps, combined_output_bytes: this.steps.reduce((n, s) => n + s.stdout_bytes + s.stderr_bytes, 0) });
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
