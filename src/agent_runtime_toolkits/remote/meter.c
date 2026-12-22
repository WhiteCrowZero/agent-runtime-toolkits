// Linux v6 measurement window. The launcher execs this image and resumes after exit.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <poll.h>
#include <sys/syscall.h>
#include <signal.h>
#include <spawn.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

typedef long long ns;
static int cg, cpu, mem, observer;
static ns interval, slow;
static atomic_int stopped;
static volatile sig_atomic_t cancelled;
static void cancel(int sig) { cancelled = sig; }
static ns now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (ns)t.tv_sec * 1000000000 + t.tv_nsec;
}
static void until(ns end) {
    struct timespec t = {end / 1000000000, end % 1000000000};
    clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL);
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
        "memory.swap.current","io.stat","cpu.pressure","memory.pressure","io.pressure","cgroup.stat",

        "/proc/stat","/proc/meminfo","/proc/loadavg","/proc/net/dev","/proc/vmstat","/proc/diskstats",
        "/proc/pressure/memory","/proc/pressure/cpu","/proc/pressure/io",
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
    ns next = now() + 10000000;
    while (!atomic_load(&stopped)) {
        if (now() >= next) {
            detail(f);
            next += ((now()-next)/slow + 1)*slow;
        }
        ns wake = now()+50000000;
        until(wake < next ? wake : next);
    }
    detail(f);
    int failed = ferror(f);
    return (failed || fclose(f)) ? (void *)1 : NULL;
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
    if (measured) raise(SIGSTOP);
    execl("/bin/sh","sh",script,NULL);
    _exit(127);
}

static int join(int dir) {
    int fd = openat(dir,"cgroup.procs",O_WRONLY|O_CLOEXEC);
    if (fd < 0) return -1;
    int failed = write(fd,"0",1) != 1;
    close(fd);
    return failed;
}

int main(int argc, char **argv) {
    if (argc < 10) return 125;
    observer = open(argv[6],O_DIRECTORY|O_RDONLY|O_CLOEXEC);
    int original = open(argv[7],O_DIRECTORY|O_RDONLY|O_CLOEXEC);
    if (strcmp(argv[6],"-") && join(observer)) ++errors;
    cg = open(argv[1],O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    interval = atoll(argv[2])*1000000;
    slow = atoll(argv[3])*1000000;
    int pico = atoi(argv[4]);
    ns limit = (ns)(atof(argv[5])*1e9);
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
        int extra = slow && verified && !pthread_create(&thread,NULL,details,NULL);
        if (slow && verified && !extra) ++errors;
        start = now();
        ns next = start;
        if (verified && interval) { sample(); next += interval; }
        kill(child,SIGCONT);
        ns shutdown = 0;
        struct pollfd fds[2] = {
            {.fd=syscall(SYS_pidfd_open, child, 0), .events=POLLIN},
            {.fd=driver > 0 ? syscall(SYS_pidfd_open, driver, 0) : -1, .events=POLLIN}
        };
        while (waitpid(child,&status,WNOHANG)==0) {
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
            if (limit && t-start > limit) cancelled = SIGALRM;
            if (driver > 0 && waitpid(driver,&driver_status,WNOHANG)==driver) {
                if (fds[1].fd >= 0) close(fds[1].fd);
                fds[1].fd = -1;
                driver = 0;
                shutdown = t;
                kill(child,SIGTERM);
            }
            if (driver < 0) cancelled = SIGTERM;
            if (idle_failure || cancelled || (shutdown && t-shutdown > 3000000000LL)) kill(-child,SIGKILL);
            ns wake = interval && verified ? next : t + 1000000000;
            if (probe && wake > t+100000000) wake = t+100000000;
            if (check_at > t && wake > check_at) wake = check_at;
            if (limit && wake > start+limit) wake = start+limit;
            if (fds[0].fd < 0 || (driver && fds[1].fd < 0)) wake = t+10000000;
            ns wait = wake - now();
            if (wait > 0) poll(fds,2,(int)((wait+999999)/1000000));
        }
        end = now();
        if (probe) { kill(probe,SIGKILL); waitpid(probe,NULL,0); }
        for (int i=0;i<2;i++) if (fds[i].fd >= 0) close(fds[i].fd);
        if (verified && interval) sample();
        if (driver > 0) { kill(-driver,SIGKILL); waitpid(driver,&driver_status,0); }
        kill(-child,SIGKILL);
        atomic_store(&stopped,1);
        if (extra) {
            void *ret;
            pthread_join(thread,&ret);
            if (ret) ++errors;
        }
    } else ++errors;
    FILE *out = fopen("fast.bin","wb");
    if (!out || fwrite(points,sizeof *points,count,out)!=(size_t)count || fclose(out)) ++errors;
    FILE *report = fopen("meter.json","w");
    if (!report) return 125;
    int code = WIFEXITED(status) ? WEXITSTATUS(status) : 128+WTERMSIG(status);
    fprintf(report,"{\"format\":1,\"pid\":%d,\"verified\":%d,\"exit_code\":%d,\"driver_status\":%d,"
            "\"start_ns\":%lld,\"end_ns\":%lld,\"errors\":%d,\"samples\":%d,\"missed\":%d,"
            "\"idle_failure\":%d,\"cancelled\":%d,\"dropped\":%d}\n",child,verified,code,driver_status,start,end,errors,count,missed,idle_failure,cancelled,dropped);
    if (fclose(report)) return 125;
    if (original >= 0 && join(original)) return 125;
    execv(argv[8],argv+8);
    return 126;
}
