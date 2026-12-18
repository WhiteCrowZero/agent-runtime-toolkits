// One short-lived reader per run. EOF on stdin detaches even if the runner dies.
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <time.h>
#include "types.h"
#include "probe.h"

static unsigned int written, dropped;
static __u64 now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

static int output(void *unused, void *data, size_t size)
{
    (void)unused;
    static const char *names[] = {"fork", "exec", "exit", "oom", "direct_reclaim", "memcg_reclaim", "wait"};
    struct event *e = data;
    struct thread *t = &e->task;
    if (size != sizeof(*e) || e->kind > WAIT || written >= 32768) {
        dropped++;
        return 0;
    }
    for (int i = 0; i < 16 && e->comm[i]; i++) {
        char c = e->comm[i];
        if (c < 32 || c > 126 || c == '"' || c == '\\') e->comm[i] = '?';
    }
    printf("{\"kind\":\"%s\",\"scope\":\"%s\",\"t_mono_ns\":%llu,\"pid\":%u,\"tid\":%u",
           names[e->kind], t->scope == HOST ? "host" : "container", e->time_ns, t->pid, t->tid);
    if (e->comm[0]) printf(",\"comm\":\"%.16s\",\"ppid\":%u", e->comm, e->parent);
    if (e->kind == DIRECT || e->kind == MEMCG)
        printf(",\"duration_ns\":%llu,\"pages\":%llu", e->duration_ns, e->pages);
    if (e->kind == EXIT || e->kind == WAIT) {
        printf(",\"wait_count\":%llu,\"wait_ns\":%llu,\"wait_max_ns\":%llu",
               t->waits, t->total_ns, t->max_ns);
        if (t->reclaim[0] || t->reclaim[1]) dropped++;
    }
    puts("}");
    written++;
    return 0;
}

static int seed(int fd, const char *spec, unsigned scope)
{
    struct thread t = {.scope = scope};
    if (sscanf(spec, "%u:%u", &t.pid, &t.tid) != 2 || !t.pid || !t.tid) return -1;
    return bpf_map_update_elem(fd, &t.tid, &t, BPF_NOEXIST);
}

int main(int argc, char **argv)
{
    if (argc < 4 || argc > 4098) return 2;
    __u64 cg = strtoull(argv[1], NULL, 10);
    struct bpf_object *obj = bpf_object__open_mem(probe_o, probe_o_len, NULL);
    if (!cg || !obj || bpf_object__load(obj)) return 3;
    int threads = bpf_object__find_map_fd_by_name(obj, "threads");
    int counters = bpf_object__find_map_fd_by_name(obj, "counters");
    __u32 key = 0;
    if (bpf_map_update_elem(counters, &key, &cg, BPF_ANY)) return 4;
    for (int i = 2; i < argc; i++)
        if (seed(threads, argv[i], i == 2 ? CONTAINER : HOST)) return 4;

    struct ring_buffer *ring = ring_buffer__new(bpf_object__find_map_fd_by_name(obj, "events"), output, NULL, NULL);
    if (!ring) return 5;
    struct bpf_link *links[16];
    struct bpf_program *prog;
    int n = 0;
    bpf_object__for_each_program(prog, obj) {
        if (n == 16 || !(links[n] = bpf_program__attach(prog))) return 6;
        n++;
    }
    printf("{\"ready\":%llu,\"probes\":%d}\n", now(), n);
    fflush(stdout);
    struct pollfd fds[] = {
        {.fd = 0, .events = POLLIN},
        {.fd = ring_buffer__epoll_fd(ring), .events = POLLIN},
    };
    for (;;) {
        if (poll(fds, 2, -1) < 0) {
            if (errno == EINTR) continue;
            return 7;
        }
        if (fds[0].revents) break;
        if (ring_buffer__poll(ring, 0) < 0) return 7;
    }
    __u64 end = now();
    while (n) bpf_link__destroy(links[--n]);
    if (ring_buffer__consume(ring) < 0) return 7;
    struct event e = {.kind = WAIT, .time_ns = end};
    __u32 tid = 0;
    while (!bpf_map_get_next_key(threads, &tid, &tid)) {
        if (bpf_map_lookup_elem(threads, &tid, &e.task)) return 8;
        output(NULL, &e, sizeof(e));
    }
    if (errno != ENOENT) return 8;
    key = 1;
    __u64 lost;
    if (bpf_map_lookup_elem(counters, &key, &lost)) return 8;
    struct rusage usage;
    getrusage(RUSAGE_SELF, &usage);
    printf("{\"end\":%llu,\"rows\":%u,\"lost\":%llu,\"reader_peak_rss_bytes\":%ld,\"reader_cpu_us\":%ld}\n",
           end, written, lost + dropped, usage.ru_maxrss * 1024L,
           (usage.ru_utime.tv_sec + usage.ru_stime.tv_sec) * 1000000L +
           usage.ru_utime.tv_usec + usage.ru_stime.tv_usec);
    ring_buffer__free(ring);
    bpf_object__close(obj);
    return fflush(stdout) || ferror(stdout);
}
