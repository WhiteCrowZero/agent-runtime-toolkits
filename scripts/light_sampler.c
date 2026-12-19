// Standalone Linux root-PID or delegated cgroup sampler. No interpreter, process-tree walks or hooks.
#define _GNU_SOURCE
#include <errno.h>
#include <limits.h>
#include <fcntl.h>
#include <linux/magic.h>
#include <sys/vfs.h>
#include <poll.h>
#include <spawn.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t target;

static void forward(int signum) {
    int saved = errno;
    if (target > 0) kill(target, signum);
    errno = saved;
}

static long long ns(clockid_t clock) {
    struct timespec t;
    if (clock_gettime(clock, &t)) abort();
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static long long hwm_bytes(void) {
    FILE *fp = fopen("/proc/self/status", "r");
    char line[256];
    long long kb = 0;
    if (fp) {
        while (fgets(line, sizeof line, fp))
            if (sscanf(line, "VmHWM: %lld", &kb) == 1) break;
        fclose(fp);
    }
    return kb * 1024;
}

static int sample(FILE *out, pid_t pid, long long ts) {
    char name[64], buf[4096];
    snprintf(name, sizeof name, "/proc/%d/stat", pid);
    FILE *fp = fopen(name, "r");
    if (!fp) return errno == ENOENT ? 0 : -1;
    size_t size = fread(buf, 1, sizeof buf - 1, fp);
    fclose(fp);
    buf[size] = 0;
    // The comm field may contain spaces, newlines and right parentheses.
    char *end = strrchr(buf, ')');
    if (!end || strlen(end) < 4) return -1;
    if (end[2] == 'Z' || end[2] == 'X') return 0;
    char *p = end + 4;
    long long fields[25];
    for (int i = 4; i <= 24; ++i) {
        fields[i] = strtoll(p, &end, 10);
        if (p == end) return -1;
        p = end;
    }
    long long rss = fields[24] * sysconf(_SC_PAGESIZE);
    long long cpu = (fields[14] + fields[15]) * 1000000LL / sysconf(_SC_CLK_TCK);
    int n = fprintf(out, "{\"scope\":\"root_pid\",\"pid\":%d,\"start_ticks\":%lld,"
                    "\"t_mono_ns\":%lld,\"read_duration_ns\":%lld,\"cpu_us\":%lld,\"rss_bytes\":%lld}\n",
                    pid, fields[22], ts, ns(CLOCK_MONOTONIC) - ts, cpu, rss);
    return n < 0 ? -1 : 1;
}

// A delegated parent is supplied explicitly. Only the child moves, before exec.
// Keep the two hot counters open and read the final high-water mark separately.
struct group {
    int parent, dir, cpu, memory;
    char name[64];
};

static int close_group(struct group *g) {
    if (g->memory >= 0) close(g->memory);
    if (g->cpu >= 0) close(g->cpu);
    if (g->dir >= 0) close(g->dir);
    int rc = 0;
    if (g->dir >= 0 && unlinkat(g->parent, g->name, AT_REMOVEDIR)) {
        perror("remove measured cgroup");
        rc = -1;
    }
    if (g->parent >= 0) close(g->parent);
    return rc;
}

static long long counter(int fd, const char *key) {
    char buf[2048];
    ssize_t len = pread(fd, buf, sizeof buf - 1, 0);
    if (len <= 0) return -1;
    buf[len] = 0;
    char *p = buf;
    if (key) {
        while (strncmp(p, key, strlen(key))) {
            p = strchr(p, '\n');
            if (!p) return -1;
            ++p;
        }
        p += strlen(key);
    }
    char *end;
    errno = 0;
    long long value = strtoll(p, &end, 10);
    return errno || p == end || (*end && *end != '\n') ? -1 : value;
}

static long long read_once(int dir, const char *file, const char *key) {
    int fd = openat(dir, file, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    long long result = counter(fd, key);
    close(fd);
    return result;
}

static int open_group(struct group *g) {
    const char *parent = getenv("ART_CGROUP_PARENT");
    if (!parent || !*parent) { errno = EINVAL; return -1; }
    g->parent = open(parent, O_DIRECTORY | O_CLOEXEC);
    if (g->parent < 0) return -1;
    struct statfs fs;
    if (fstatfs(g->parent, &fs)) return -1;
    if (fs.f_type != CGROUP2_SUPER_MAGIC) { errno = ENODEV; return -1; }
    snprintf(g->name, sizeof g->name, "art-target-%d", getpid());
    if (mkdirat(g->parent, g->name, 0700)) return -1;
    g->dir = openat(g->parent, g->name, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (g->dir < 0) {
        unlinkat(g->parent, g->name, AT_REMOVEDIR);
        return -1;
    }
    g->cpu = openat(g->dir, "cpu.stat", O_RDONLY | O_CLOEXEC);
    g->memory = openat(g->dir, "memory.current", O_RDONLY | O_CLOEXEC);
    if (g->cpu < 0 || g->memory < 0) return -1;
    if (counter(g->cpu, "usage_usec ") < 0 || counter(g->memory, NULL) < 0) {
        errno = EIO;
        return -1;
    }
    return 0;
}

static int launch(pid_t *pid, char **args, struct group *g) {
    if (g->dir < 0) return posix_spawnp(pid, args[0], NULL, NULL, args, environ);
    int ack[2];
    if (pipe2(ack, O_CLOEXEC)) return errno;
    *pid = fork();
    if (*pid == 0) {
        close(ack[0]);
        int fd = openat(g->dir, "cgroup.procs", O_WRONLY | O_CLOEXEC);
        if (fd >= 0 && write(fd, "0", 1) == 1 &&
            read_once(g->dir, "cgroup.procs", NULL) == getpid()) {
            execvp(args[0], args);
        }
        int failure = errno ? errno : EIO;
        if (write(ack[1], &failure, sizeof failure) < 0) _exit(125);
        _exit(127);
    }
    int failure = errno;
    close(ack[1]);
    if (*pid > 0) {
        ssize_t n;
        do { n = read(ack[0], &failure, sizeof failure); } while (n < 0 && errno == EINTR);
        if (n == 0) failure = 0;
        else {
            if (n != sizeof failure) failure = EIO;
            while (waitpid(*pid, NULL, 0) < 0 && errno == EINTR) {}
        }
    }
    close(ack[0]);
    return failure;
}

static int sample_group(FILE *out, const struct group *g, long long ts) {
    long long cpu = counter(g->cpu, "usage_usec ");
    long long memory = counter(g->memory, NULL);
    if (cpu < 0 || memory < 0) return -1;
    int n = fprintf(out, "{\"scope\":\"cgroup_v2\",\"t_mono_ns\":%lld,\"read_duration_ns\":%lld,"
                    "\"cpu_us\":%lld,\"memory_current_bytes\":%lld}\n",
                    ts, ns(CLOCK_MONOTONIC) - ts, cpu, memory);
    return n < 0 ? -1 : 1;
}

int main(int argc, char **argv) {
    int grouped = argc > 3 && !strcmp(argv[3], "--cgroup");
    int sep = 3 + grouped;
    if (argc < sep + 2 || strcmp(argv[sep], "--")) {
        fprintf(stderr, "Usage: %s NEW_OUTPUT_DIR INTERVAL_MS [--cgroup] -- PROGRAM [ARG...]\n", argv[0]);
        return 2;
    }
    char *end;
    long interval = strtol(argv[2], &end, 10);
    if (*end || end == argv[2] || interval < 0 || interval > INT_MAX) return 2;
    if (mkdir(argv[1], 0700)) { perror("output"); return 2; }
    char path[PATH_MAX];
    snprintf(path, sizeof path, "%s/report.json", argv[1]);
    FILE *report = fopen(path, "wex");
    snprintf(path, sizeof path, "%s/light.jsonl", argv[1]);
    FILE *out = interval ? fopen(path, "wex") : NULL;
    if (!report || (interval && !out)) { perror("create"); return 2; }
    struct group group = { .parent = -1, .dir = -1, .cpu = -1, .memory = -1 };
    if (grouped && open_group(&group)) {
        perror("ART_CGROUP_PARENT");
        close_group(&group);
        return 125;
    }
    long long start = ns(CLOCK_MONOTONIC);
    pid_t child;
    int err = launch(&child, argv + sep + 1, &group);
    if (err) { fprintf(stderr, "spawn: %s\n", strerror(err)); close_group(&group); return 127; }
    target = child;
    const struct sigaction handler = { .sa_handler = forward };
    sigaction(SIGTERM, &handler, NULL);
    sigaction(SIGINT, &handler, NULL);
    sigaction(SIGHUP, &handler, NULL);
    long long next = start, period = interval * 1000000LL, count = 0, errors = 0;
    long long previous = start, gap = 0, flush = start, sampler_cpu = 0;
    int status;
    struct pollfd fd = { .fd = syscall(SYS_pidfd_open, child, 0), .events = POLLIN };
    if (interval && fd.fd < 0) { perror("pidfd_open"); ++errors; }
    while (interval && fd.fd >= 0) {
        long long now = ns(CLOCK_MONOTONIC);
        if (now >= next) {
            long long cpu_start = ns(CLOCK_PROCESS_CPUTIME_ID);
            int ok = grouped ? sample_group(out, &group, now) : sample(out, child, now);
            if (ok < 0) ++errors;
            if (!ok) break;
            if (ok > 0) {
                ++count;
                if (now - previous > gap) gap = now - previous;
                previous = now;
                if (now - flush >= 5000000000LL) {
                    if (fflush(out)) ++errors;
                    flush = now;
                }
            }
            sampler_cpu += ns(CLOCK_PROCESS_CPUTIME_ID) - cpu_start;
            now = ns(CLOCK_MONOTONIC);
            next += ((now - next) / period + 1) * period;
        }
        int rc = poll(&fd, 1, (next - now + 999999LL) / 1000000LL);
        if (rc > 0) break;
        if (rc < 0 && errno != EINTR) { ++errors; break; }
    }
    if (fd.fd >= 0) close(fd.fd);
    while (waitpid(child, &status, 0) < 0)
        if (errno != EINTR) { perror("waitpid"); return 2; }
    target = 0;
    long long finish = ns(CLOCK_MONOTONIC);
    long written = out ? ftell(out) : 0;
    if (written < 0) ++errors;
    if (out && fclose(out)) ++errors;
    int code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
    if (finish - previous > gap) gap = finish - previous;
    fprintf(report, "{\"scope\":\"%s\",\"exit_code\":%d,\"samples\":%lld,",
            grouped ? "cgroup_v2" : "root_pid", code, count);
    if (grouped) {
        long long cpu = counter(group.cpu, "usage_usec ");
        long long peak = read_once(group.dir, "memory.peak", NULL);
        long long oom = read_once(group.dir, "memory.events", "oom_kill ");
        fprintf(report, "\"group\":\"%s\",\"cpu_us\":%lld,", group.name, cpu);
        if (peak >= 0) fprintf(report, "\"memory_peak_bytes\":%lld,", peak);
        else fputs("\"memory_peak_bytes\":null,", report);
        fprintf(report, "\"oom_kill\":%lld,", oom);
        if (cpu < 0 || oom < 0) ++errors;
        if (close_group(&group)) ++errors;
    }
    if (interval) {
        long long expected = (finish - start) / period;
        if (expected < 1) expected = 1;
        fprintf(report, "\"max_gap_ns\":%lld,\"coverage\":%.8f,", gap,
                count >= expected ? 1.0 : (double)count / expected);
    }
    fprintf(report, "\"sampler_cpu_ns\":%lld,\"written_bytes\":%ld,", sampler_cpu, written);
    fprintf(report, "\"errors\":%lld,\"interval_ms\":%ld,\"window_start_ns\":%lld,\"window_end_ns\":%lld,"
            "\"wall_ns\":%lld,\"observer_cpu_ns\":%lld,\"observer_peak_rss_bytes\":%lld}\n",
            errors, interval, start, finish, finish - start,
            ns(CLOCK_PROCESS_CPUTIME_ID), hwm_bytes());
    int failed = ferror(report);
    if (fclose(report) || failed || errors) {
        fprintf(stderr, "Incomplete observer output\n");
        return code ? code : 125;
    }
    return code;
}
