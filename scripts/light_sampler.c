// Standalone Linux root-PID sampler. No interpreter, process-tree walks or hooks.
#define _GNU_SOURCE
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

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

int main(int argc, char **argv) {
    if (argc < 5 || strcmp(argv[3], "--")) {
        fprintf(stderr, "Usage: %s NEW_OUTPUT_DIR INTERVAL_MS -- PROGRAM [ARG...]\n", argv[0]);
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
    long long start = ns(CLOCK_MONOTONIC);
    pid_t child;
    int err = posix_spawnp(&child, argv[4], NULL, NULL, argv + 4, environ);
    if (err) { fprintf(stderr, "spawn: %s\n", strerror(err)); return 127; }
    long long next = start, period = interval * 1000000LL, count = 0, errors = 0;
    int status;
    struct pollfd fd = { .fd = syscall(SYS_pidfd_open, child, 0), .events = POLLIN };
    if (interval && fd.fd < 0) { perror("pidfd_open"); ++errors; }
    while (interval && fd.fd >= 0) {
        long long now = ns(CLOCK_MONOTONIC);
        if (now >= next) {
            int ok = sample(out, child, now);
            if (ok < 0) ++errors;
            if (!ok) break;
            count += ok > 0;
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
    long long finish = ns(CLOCK_MONOTONIC);
    if (out && fclose(out)) ++errors;
    int code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
    fprintf(report, "{\"scope\":\"root_pid\",\"exit_code\":%d,\"samples\":%lld,\"errors\":%lld,"
            "\"interval_ms\":%ld,\"window_start_ns\":%lld,\"window_end_ns\":%lld,"
            "\"wall_ns\":%lld,\"observer_cpu_ns\":%lld,\"observer_peak_rss_bytes\":%lld}\n",
            code, count, errors, interval, start, finish, finish - start,
            ns(CLOCK_PROCESS_CPUTIME_ID), hwm_bytes());
    if (fclose(report) || errors) fprintf(stderr, "Incomplete observer output\n");
    return code;
}
