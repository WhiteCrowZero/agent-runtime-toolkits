// Linux v7 measurement window. The launcher execs this image and resumes after exit.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <poll.h>
#include <sys/syscall.h>
#include <signal.h>
#include <spawn.h>
#include <sys/eventfd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

typedef long long ns;
static int cg, cpu, mem, observer;
static ns interval, slow;
static int stop_fd, events[2];
static volatile sig_atomic_t cancelled;
static void cancel(int sig) { cancelled = sig; }
static ns now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (ns)t.tv_sec * 1000000000 + t.tv_nsec;
}
static ns process_cpu(void) {
    struct timespec ts;
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &ts);
    return (ns)ts.tv_sec*1000000000 + ts.tv_nsec;
}
static ns number(char *buf, const char *key) {
    char *p = strstr(buf, key);
    return p ? atoll(p + strlen(key)) : -1;
}
static int readbuf(int fd, char *buf, int size) {
    int n = pread(fd, buf, size - 1, 0);
    buf[n > 0 ? n : 0] = 0;
    return n;
}
static int load(int dir, const char *path, char *buf, int size) {
    int fd = openat(dir, path, O_RDONLY | O_CLOEXEC);
    int n = readbuf(fd, buf, size);
    if (fd >= 0) close(fd);
    return n;
}
static int errors, missed, count;
struct point { ns t, duration, total, user, system, memory; };
static struct point points[32768];
static int dropped;
static void sample(void) {
    if (count == 32768) { ++dropped; return; }
    char buf[2048], val[64];
    ns t = now();
    if (readbuf(cpu, buf, sizeof buf) < 1 || readbuf(mem, val, sizeof val) < 1) { ++errors; return; }
    points[count++] = (struct point){t, now()-t, number(buf, "usage_usec "), number(buf, "\nuser_usec "),
                                      number(buf, "system_usec "), atoll(val)};
}
// Preserve raw kernel fields for host-side decoding. Never read environ or cmdline.
static void dump(FILE *f, int dir, const char *path) {
    char buf[65536];
    int n = load(dir, path, buf, sizeof buf);
    fprintf(f, "@%s %d\n", path, n < 0 ? -errno : n);
    if (n > 0) fwrite(buf, 1, n, f);
}
static ns start_ticks(int dir) {
    char b[2048];
    if (load(dir, "stat", b, sizeof b) <= 0) return -1;
    char *p = strrchr(b, ')');
    if (!p || strlen(p) < 4) return -1;
    p += 4;
    for (int i=4; i<22; i++) strtoll(p, &p, 10);
    return atoll(p);
}
static void detail(FILE *f) {
    ns start = now();
    fprintf(f, "#%lld\n", start);
    const char *files[] = {"cpu.stat","memory.current","memory.peak","memory.events","memory.stat",
        "memory.swap.current","io.stat","cgroup.stat",
        "/proc/stat","/proc/meminfo","/proc/loadavg","/proc/net/dev","/proc/vmstat","/proc/diskstats",
        "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq","/sys/class/thermal/thermal_zone0/temp",NULL};
    for (int i=0; files[i]; i++) dump(f,cg,files[i]);
    const char *costs[] = {"cpu.stat","memory.current","io.stat",NULL};
    for (int i=0; costs[i]; i++) {
        char buf[8192];
        int n = load(observer, costs[i], buf, sizeof buf);
        fprintf(f, "@observer/%s %d\n", costs[i], n);
        if (n > 0) fwrite(buf,1,n,f);
    }
    char members[16384];
    int size = load(cg,"cgroup.procs",members,sizeof members);
    int skipped = size < 0 || size == sizeof members - 1;
    for (char *s=strtok(members,"\n"); s; s=strtok(NULL,"\n")) {
        if (now()-start > 100000000) { ++skipped; break; }
        char path[64];
        snprintf(path,sizeof path,"/proc/%d",atoi(s));
        int dir = open(path,O_DIRECTORY | O_RDONLY | O_CLOEXEC);
        if (dir < 0) { ++skipped; continue; }
        ns ticks = start_ticks(dir);
        fprintf(f, "P%d %lld\n",atoi(s),ticks);
        dump(f,dir,"status");
        dump(f,dir,"io");
        ns t = now();
        dump(f,dir,"smaps_rollup");
        fprintf(f, "E%lld %lld\n",start_ticks(dir),now()-t);
        close(dir);
    }
    fprintf(f, "!%lld %d\n",now()-start,skipped);
}
static void *details(void *arg) {
    (void)arg;
    FILE *f = fopen("detail.raw","w");
    if (!f) return (void *)1;
    static char buffer[65536];
    setvbuf(f, buffer, _IOFBF, sizeof buffer);
    ns next = now() + 10000000;
    // Sleep until the next sample or process exit. Never rescan an empty group.
    struct pollfd stop = {.fd=stop_fd, .events=POLLIN};
    for (;;) {
        if (now() >= next) {
            detail(f);
            next += ((now()-next)/slow + 1)*slow;
        }
        ns wait = next - now();
        int rc = poll(&stop, 1, wait > 0 ? (int)((wait+999999)/1000000) : 0);
        if (rc > 0) {
            uint64_t command;
            if (read(stop_fd,&command,sizeof command) != sizeof command || (command & 1)) break;
            next = now();  // session boundary, including short tasks
        }
        if (rc < 0 && errno != EINTR) { fclose(f); return (void *)1; }
    }
    int failed = ferror(f);
    return (failed || fclose(f)) ? (void *)1 : NULL;
}

static int finish_details(pthread_t thread, void **ret) {
    struct timespec limit;
    if (clock_gettime(CLOCK_MONOTONIC, &limit)) return -1;
    limit.tv_sec += 3;
    return pthread_clockjoin_np(thread, ret, CLOCK_MONOTONIC, &limit);
}

static pid_t launch(const char *script, int measured) {
    pid_t pid = fork();
    if (pid != 0) return pid;
    setsid();
    if (measured && cg >= 0) {
        int fd = openat(cg,"cgroup.procs",O_WRONLY|O_CLOEXEC);
        if (fd < 0 || write(fd,"0",1)!=1) _exit(125);
        char b[128];
        if (load(cg,"cgroup.procs",b,sizeof b)<=0 || atoi(b)!=getpid()) _exit(125);
    }
    // Give only the bridge (or Pico driver) a write end, after using cgroup fds.
    if (dup2(events[1], 3) < 0) _exit(125);
    if (measured) raise(SIGSTOP);
    execl("/bin/sh","sh",script,NULL);
    _exit(127);
}

// PicoClaw is PID 1 inside its namespace. Signal it, not the waiting
// bubblewrap parent, so we observe the actual gateway exit status.
static void stop_gateway(pid_t wrapper) {
    char path[96], buf[80];
    snprintf(path, sizeof path, "/proc/%d/task/%d/children", wrapper, wrapper);
    if (load(AT_FDCWD, path, buf, sizeof buf) > 0) {
        pid_t child = atoi(buf);
        if (child > 0 && getpgid(child) == wrapper && kill(child, SIGTERM) == 0) return;
    }
    kill(wrapper, SIGTERM);
}

static int join(int dir) {
    int fd = openat(dir,"cgroup.procs",O_WRONLY|O_CLOEXEC);
    if (fd < 0) return -1;
    int failed = write(fd,"0",1) != 1;
    close(fd);
    return failed;
}

// Record observations on one edge clock. Do not parse or persist model output.
// ZeroClaw flushes a "> " prompt before reading each REPL command.
static struct phase { ns time, usage, memory; } ready, submitted, done;
static int gated_repl;
static void drain(int repl) {
    static int line_start = 1, greater;
    char buf[4096], stat[2048];
    ssize_t n;
    while ((n = read(events[0], buf, sizeof buf)) > 0) {
        for (ssize_t i=0; i<n; ++i) {
            char c = buf[i];
            if (repl) {
                int prompt = greater && c == ' ';
                greater = line_start && c == '>';
                line_start = c == '\n' || c == '\r';
                if (!prompt) continue;
                c = ready.time ? 'D' : 'R';
            }
            struct phase *p = c=='R' ? &ready : c=='S' ? &submitted : c=='D' ? &done : NULL;
            if (!p || p->time) continue;
            p->time = now();
            p->usage = readbuf(cpu,stat,sizeof stat)>0 ? number(stat,"usage_usec ") : -1;
            p->memory = readbuf(mem,stat,sizeof stat)>0 ? atoll(stat) : -1;
            if (repl && c=='R' && !gated_repl) submitted = ready;
        }
    }
}

static void emit_phase(FILE *out, const char *name, struct phase p) {
    if (!p.time) return;
    fprintf(out,",\"%s\":{\"t_mono_ns\":%lld",name,p.time);
    if (p.usage >= 0) fprintf(out,",\"cpu_us\":%lld",p.usage);
    if (p.memory >= 0) fprintf(out,",\"memory_bytes\":%lld",p.memory);
    fputc('}',out);
}

// Resident mode observes an already delegated group. EOF ends the lifetime.
// F closes a segment after a case, including any preceding inter-task idle.
// The controller consumes the closed files before issuing the next F.
static int resident(char **argv) {
    cg = open(argv[1], O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    observer = open(argv[6], O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    interval = atoll(argv[2])*1000000;
    slow = atoll(argv[3])*1000000;
    cpu = openat(cg, "cpu.stat", O_RDONLY|O_CLOEXEC);
    mem = openat(cg, "memory.current", O_RDONLY|O_CLOEXEC);
    if (cg >= 0 && (cpu < 0 || mem < 0 || interval <= 0)) return 125;
    struct pollfd input = {.fd=STDIN_FILENO, .events=POLLIN};
    for (;;) {
        ns initial = process_cpu(), next = now();
        count = dropped = missed = errors = 0;
        pthread_t thread;
        stop_fd = slow && cg >= 0 ? eventfd(0,EFD_CLOEXEC) : -1;
        int extra = stop_fd >= 0 && !pthread_create(&thread,NULL,details,NULL);
        if (slow && cg >= 0 && !extra) ++errors;
        for (;;) {
            if (cg >= 0 && now() >= next) {
                sample();
                ns skip = (now()-next)/interval;
                missed += skip;
                next += (skip+1)*interval;
            }
            ns wait = next-now();
            int rc = poll(&input,1,cg < 0 ? -1 : wait > 0 ? (int)((wait+999999)/1000000) : 0);
            if (rc > 0) {
                char command;
                if (read(STDIN_FILENO,&command,1) != 1) return 0;
                if (command == 'F') break;
                uint64_t refresh = 2;
                if (extra && write(stop_fd,&refresh,sizeof refresh) != sizeof refresh) ++errors;
            }
            if (rc < 0 && errno != EINTR) return 125;
        }
        if (cg >= 0) sample();
        if (extra) {
            uint64_t stop = 1;
            while (write(stop_fd,&stop,sizeof stop)<0 && errno==EINTR) {}
            void *ret;
            if (finish_details(thread, &ret)) _exit(125);  // resident controller owns the queue
            if (ret || rename("detail.raw","segment.raw")) ++errors;
        }
        if (stop_fd >= 0) close(stop_fd);
        FILE *out = fopen("fast.bin","wb");
        if (!out || fwrite(points,sizeof *points,count,out)!=(size_t)count || fclose(out)) return 125;
        printf("{\"errors\":%d,\"missed\":%d,\"samples\":%d,\"dropped\":%d,\"meter_cpu_ns\":%lld}\n",
               errors,missed,count,dropped,process_cpu()-initial);
        fflush(stdout);
    }
}

// In isolated mode this process also owns the serial queue. Even a failed
// measurement must return to the edge client with the original run ID.
static int resume_client(char **argv, int original, const char *failure) {
    if (strcmp(argv[7], "-") && (original < 0 || join(original))) failure = "restore_cgroup";
    if (failure) setenv("ART_METER_FAILURE", failure, 1);
    execv(argv[8], argv+8);
    return 126;
}

int main(int argc, char **argv) {
    if (argc == 7 && !strcmp(argv[4],"resident")) return resident(argv);
    ns initial_cpu = process_cpu();
    int repl = getenv("ART_REPL") && atoi(getenv("ART_REPL"));
    if (argc < 10) return 125;
    unsetenv("ART_METER_FAILURE");
    int original = open(argv[7],O_DIRECTORY|O_RDONLY|O_CLOEXEC);
    if (pipe2(events, O_CLOEXEC) || fcntl(events[0], F_SETFL, O_NONBLOCK))
        return resume_client(argv, original, "events");
    observer = open(argv[6],O_DIRECTORY|O_RDONLY|O_CLOEXEC);
    if (strcmp(argv[6],"-") && join(observer)) ++errors;
    cg = open(argv[1],O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    if (cg < 0 && strcmp(argv[1], "-")) return resume_client(argv, original, "open_cgroup");
    interval = atoll(argv[2])*1000000;
    slow = atoll(argv[3])*1000000;
    int pico = atoi(argv[4]);
    ns limit = (ns)(atof(argv[5])*1e9);
    ns startup = (ns)(atof(getenv("ART_STARTUP_SECONDS") ?: "180")*1e9);
    ns cleanup = (ns)(atof(getenv("ART_CLEANUP_SECONDS") ?: "30")*1e9);
    gated_repl = repl && getenv("ART_GATE_SECONDS") && atoi(getenv("ART_GATE_SECONDS"));
    const char *timeout_stage = NULL;
    cpu = openat(cg,"cpu.stat",O_RDONLY|O_CLOEXEC);
    mem = openat(cg,"memory.current",O_RDONLY|O_CLOEXEC);
    int status = 0, driver_status = 0, verified = 0;
    pid_t child = launch("agent.sh",1), driver = 0;
    struct sigaction sa = {.sa_handler=cancel};
    sigaction(SIGTERM,&sa,NULL);
    sigaction(SIGINT,&sa,NULL);
    const char *window = getenv("ART_IDLE_WINDOW");
    ns check_at = window ? now() + atoll(window)*1000000000LL : 0;
    unsetenv("ART_IDLE_WINDOW");
    pid_t probe = 0;
    int idle_failure = 0;
    ns start = now(), end = start;
    if (child > 0 && waitpid(child,&status,WUNTRACED)==child && WIFSTOPPED(status)) {
        verified = cg >= 0;
        if (pico) driver = launch("driver.sh",0);
        pthread_t thread;
        stop_fd = slow && verified ? eventfd(0,EFD_CLOEXEC) : -1;
        int extra = stop_fd >= 0 && !pthread_create(&thread,NULL,details,NULL);
        if (slow && verified && !extra) ++errors;
        start = now();
        ns next = start;
        if (verified && interval) { sample(); next += interval; }
        kill(child,SIGCONT);
        ns shutdown = 0;
        struct pollfd fds[3] = {
            {.fd=syscall(SYS_pidfd_open, child, 0), .events=POLLIN},
            {.fd=driver > 0 ? syscall(SYS_pidfd_open, driver, 0) : -1, .events=POLLIN},
            {.fd=events[0], .events=POLLIN}
        };
        for (;;) {
            // A readable pidfd already tells us when a child can be reaped.
            if ((fds[0].fd < 0 || fds[0].revents) && waitpid(child,&status,WNOHANG)==child) break;
            if (fds[2].revents & POLLIN) drain(repl);
            ns t = now();
            if (interval && verified && t >= next) {
                sample();
                ns skip = (now()-next)/interval;
                missed += skip;
                next += (skip+1)*interval;
            }
            // Only start a control probe when the task could actually be idle.
            // Keep resource sampling and signal handling active during the RPC.
            if (check_at && t >= check_at && !cancelled && !shutdown) {
                if (!probe) {
                    char *args[] = {argv[8], "-m", "agent_runtime_toolkits.remote.client", "--check-idle", NULL};
                    if (posix_spawn(&probe, argv[8], NULL, NULL, args, environ)) {
                        probe = 0;
                        idle_failure = 2;
                    }
                } else {
                    int result;
                    if (waitpid(probe, &result, WNOHANG) == probe) {
                        probe = 0;
                        int code = WIFEXITED(result) ? WEXITSTATUS(result) : 0;
                        if (code == 10) idle_failure = 1;
                        else if (code < 11 || code > 210) idle_failure = 2;
                        else check_at = t + (code-10)*3000000000LL;
                    } else if (t - check_at > 30000000000LL) idle_failure = 2;
                }
            }
            if (gated_repl && ready.time && !submitted.time && !access("submitted", F_OK))
                submitted.time = t; // The gate provides the exact snapshot to collect().
            ns deadline = done.time ? done.time + cleanup :
                          submitted.time ? (limit ? submitted.time + limit : 0) : start + startup;
            if (!cancelled && deadline && t >= deadline) {
                cancelled = SIGALRM;
                timeout_stage = done.time ? "shutdown" : submitted.time ? "task" : "startup";
            }
            if (driver > 0 && (fds[1].fd < 0 || fds[1].revents) &&
                    waitpid(driver,&driver_status,WNOHANG)==driver) {
                if (fds[1].fd >= 0) close(fds[1].fd);
                fds[1].fd = -1;
                driver = 0;
                shutdown = t;
                stop_gateway(child);
            }
            if (driver < 0) cancelled = SIGTERM;
            if (idle_failure || cancelled || (shutdown && t-shutdown > 3000000000LL)) kill(-child,SIGKILL);
            ns wake = interval && verified ? next : t + 60000000000LL;
            if (shutdown && wake > shutdown+3000000000LL) wake = shutdown+3000000000LL;
            if (probe && wake > t+100000000) wake = t+100000000;
            if (check_at > t && wake > check_at) wake = check_at;
            if (deadline && wake > deadline) wake = deadline;
            if (fds[0].fd < 0 || (driver && fds[1].fd < 0)) wake = t+10000000;
            ns wait = wake - now();
            // Always refresh pidfd readiness after a kill, even past the deadline.
            poll(fds,3,wait > 0 ? (int)((wait+999999)/1000000) : 1);
        }
        drain(repl);
        end = now();
        if (extra) {
            uint64_t stop = 1;
            while (write(stop_fd,&stop,sizeof stop)<0 && errno==EINTR) {}
        }
        if (probe) { kill(probe,SIGKILL); waitpid(probe,NULL,0); }
        for (int i=0;i<2;i++) if (fds[i].fd >= 0) close(fds[i].fd);
        if (verified && interval) sample();
        if (driver > 0) { kill(-driver,SIGKILL); waitpid(driver,&driver_status,0); }
        kill(-child,SIGKILL);

        if (extra) {
            void *ret;
            if (finish_details(thread, &ret)) return resume_client(argv, original, "detail_timeout");
            if (ret) ++errors;
        }
    } else ++errors;
    close(events[0]);
    close(events[1]);
    FILE *out = fopen("fast.bin","wb");
    if (!out || fwrite(points,sizeof *points,count,out)!=(size_t)count || fclose(out)) ++errors;
    FILE *report = fopen("meter.json","w");
    if (!report) return resume_client(argv, original, "meter_open");
    int code = WIFEXITED(status) ? WEXITSTATUS(status) : 128+WTERMSIG(status);
    fprintf(report,"{\"format\":1,\"pid\":%d,\"verified\":%d,\"exit_code\":%d,\"driver_status\":%d,"
            "\"start_ns\":%lld,\"end_ns\":%lld,\"errors\":%d,\"samples\":%d,\"missed\":%d,"
            "\"idle_failure\":%d,\"cancelled\":%d,\"dropped\":%d",child,verified,code,driver_status,start,end,errors,count,missed,idle_failure,cancelled,dropped);
    if (timeout_stage) fprintf(report,",\"timeout_stage\":\"%s\"",timeout_stage);
    emit_phase(report,"harness_ready",ready);
    emit_phase(report,"task_submit",submitted);
    emit_phase(report,"task_done",done);
    fprintf(report,",\"meter_cpu_ns\":%lld}\n", process_cpu()-initial_cpu);
    int failed = ferror(report);
    if (fclose(report) || failed) return resume_client(argv, original, "meter_write");
    return resume_client(argv, original, NULL);
}
