#include <linux/types.h>

enum scope { HOST = 1, CONTAINER };
enum kind { FORK, EXEC, EXIT, OOM, DIRECT, MEMCG, WAIT };
struct thread {
    __u32 pid, tid, scope;
    __u64 runnable, reclaim[2];
    __u64 waits, total_ns, max_ns;
};
struct event {
    struct thread task;
    __u64 time_ns, duration_ns, pages;
    __u32 kind, parent;
    char comm[16];
};
