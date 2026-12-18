// SPDX-License-Identifier: GPL-2.0
#include <linux/bpf.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_core_read.h>
#include "types.h"

char LICENSE[] SEC("license") = "GPL";
struct task_struct {
    int pid, tgid;
    struct task_struct *real_parent;
    char comm[16];
} __attribute__((preserve_access_index));

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 4096);
    __type(key, __u32);
    __type(value, struct thread);
} threads SEC(".maps");
struct {
    __uint(type, BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries, 256 * 1024);
} events SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 2);
    __type(key, __u32);
    __type(value, __u64);
} counters SEC(".maps"); // 0 = target cgroup, 1 = losses

static __always_inline void lost(void)
{
    __u32 key = 1;
    __u64 *n = bpf_map_lookup_elem(&counters, &key);
    if (n) __sync_fetch_and_add(n, 1);
}

static __always_inline struct thread *lookup(__u32 tid)
{
    return bpf_map_lookup_elem(&threads, &tid);
}

// Docker exec enters the task cgroup independently of the container's init tree.
static __always_inline struct thread *track(struct task_struct *p, __u32 scope)
{
    __u32 id = BPF_CORE_READ(p, pid);
    struct thread *t = lookup(id);
    if (t) return t;
    if (!scope) {
        __u32 key = 0;
        __u64 *cg = bpf_map_lookup_elem(&counters, &key);
        if (!cg || bpf_get_current_cgroup_id() != *cg) return 0;
        scope = CONTAINER;
    }
    struct thread item = {.tid = id, .pid = BPF_CORE_READ(p, tgid), .scope = scope};
    if (bpf_map_update_elem(&threads, &id, &item, BPF_NOEXIST)) lost();
    return lookup(id);
}

static __always_inline void emit(struct task_struct *p, struct thread *t, __u32 kind,
                                 __u64 duration, __u64 pages)
{
    if (!t) return;
    struct event e = {.task = *t, .kind = kind, .time_ns = bpf_ktime_get_ns(),
                      .duration_ns = duration, .pages = pages};
    if (p) {
        e.parent = BPF_CORE_READ(p, real_parent, tgid);
        bpf_core_read_str(e.comm, sizeof(e.comm), &p->comm);
    }
    if (bpf_ringbuf_output(&events, &e, sizeof(e), 0)) lost();
}

#define TASK(i) ((struct task_struct *)ctx->args[i])
#define PROBE(name) SEC("raw_tp/" #name) int on_##name(struct bpf_raw_tracepoint_args *ctx)

PROBE(sched_process_exit)
{
    __u32 tid = BPF_CORE_READ(TASK(0), pid);
    struct thread *t = lookup(tid);
    if (t) {
        emit(TASK(0), t, EXIT, 0, 0);
        bpf_map_delete_elem(&threads, &tid);
    }
    return 0;
}

PROBE(sched_process_fork)
{
    struct thread *parent = lookup(BPF_CORE_READ(TASK(0), pid));
    emit(TASK(1), track(TASK(1), parent ? parent->scope : 0), FORK, 0, 0);
    return 0;
}

PROBE(sched_process_exec)
{
    // A non-leader exec changes TID to TGID.
    __u32 old = ctx->args[1], id = BPF_CORE_READ(TASK(0), pid);
    if (old != id) {
        struct thread *t = lookup(old);
        if (t) {
            struct thread copy = *t;
            copy.tid = copy.pid = id;
            bpf_map_delete_elem(&threads, &old);
            if (bpf_map_update_elem(&threads, &id, &copy, BPF_ANY)) lost();
        }
    }
    emit(TASK(0), track(TASK(0), 0), EXEC, 0, 0);
    return 0;
}

// The formatted tracepoint keeps pid after the common trace header even on
// kernels where the raw argument was changed from a PID to a task pointer.
struct victim { __u64 common; __u32 pid; };
SEC("tp/oom/mark_victim")
int on_mark_victim(struct victim *ctx)
{
    emit(0, lookup(ctx->pid), OOM, 0, 0);
    return 0;
}

static __always_inline int reclaim(int index, int begin, __u64 pages)
{
    struct task_struct *p = (void *)bpf_get_current_task();
    struct thread *t = track(p, 0);
    if (!t) return 0;
    __u64 now = bpf_ktime_get_ns(), start = t->reclaim[index];
    if (begin) {
        if (start) lost();
        t->reclaim[index] = now;
    } else if (start) {
        t->reclaim[index] = 0;
        emit(p, t, index ? MEMCG : DIRECT, now - start, pages);
    } else lost();
    return 0;
}
PROBE(mm_vmscan_direct_reclaim_begin) { return reclaim(0, 1, 0); }
PROBE(mm_vmscan_direct_reclaim_end) { return reclaim(0, 0, ctx->args[0]); }
PROBE(mm_vmscan_memcg_reclaim_begin) { return reclaim(1, 1, 0); }
PROBE(mm_vmscan_memcg_reclaim_end) { return reclaim(1, 0, ctx->args[0]); }

static __always_inline int enqueue(struct task_struct *p)
{
    struct thread *t = lookup(BPF_CORE_READ(p, pid));
    if (t && !t->runnable) t->runnable = bpf_ktime_get_ns();
    return 0;
}
PROBE(sched_wakeup) { return enqueue(TASK(0)); }
PROBE(sched_wakeup_new) { return enqueue(TASK(0)); }

PROBE(sched_switch)
{
    // A preempted or still-runnable previous task re-enters the run queue.
    if (ctx->args[0] || ctx->args[3] == 0) enqueue(TASK(1));
    struct thread *t = lookup(BPF_CORE_READ(TASK(2), pid));
    if (t && t->runnable) {
        __u64 now = bpf_ktime_get_ns(), since = t->runnable;
        t->runnable = 0;
        if (now >= since) {
            __u64 delay = now - since;
            t->waits++;
            t->total_ns += delay;
            if (delay > t->max_ns) t->max_ns = delay;
        }
    }
    return 0;
}
