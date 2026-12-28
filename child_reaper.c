/* Linux fixture process lifetime only. One child tree per invocation.
 * No turn policy, shell, command parsing or access to unrelated processes. */
#define _GNU_SOURCE
#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

static int number(const char *s) {
    char *end;
    long n = strtol(s, &end, 10);
    if (s == end || *end || n < -1 || n > INT_MAX) _exit(125);
    return (int)n;
}

static int fixture(const char *script) {
    char root[PATH_MAX];
    struct stat info;
    const char *prefix = "/tmp/runner-rattle-";
    if (!getenv("TICO_SYNTHETIC") || strcmp(getenv("TICO_SYNTHETIC"), "1") ||
        strncmp(script, prefix, strlen(prefix)) || !realpath(script, root) || strcmp(script, root))
        return 0;
    char *dir = strchr(root + strlen(prefix), '/');
    if (!dir || strncmp(dir, "/fake/", 6) || strchr(dir + 6, '/')) return 0;
    *dir = 0;
    return !stat(root, &info) && S_ISDIR(info.st_mode) && info.st_uid == getuid() && !(info.st_mode & 077);
}

#define MAX_KEEP 32
struct selection {
    int pids[MAX_KEEP];
    int size, all, cancelled;
};

/* The list can exempt children, never nominate a signal target. An exit
 * consumes its exemption so a recycled number cannot inherit it. */
static int selected(struct selection *keep, int pid, int retire) {
    for (int i = 0; i < keep->size; i++) {
        if (keep->pids[i] == pid) {
            if (retire) keep->pids[i] = 0;
            return 1;
        }
    }
    return 0;
}

static void transfer(struct selection *keep, int control) {
    if (keep->cancelled) return;
    if (control < 0) {
        keep->all = 1; /* standalone --reap fixture only */
        return;
    }
    ssize_t n = read(control, keep->pids, sizeof keep->pids);
    keep->size = n > 0 && n % sizeof(int) == 0 ? (int)(n / sizeof(int)) : 0;
}

/* Never copy arguments or arbitrary process names into a status record. */
static int python_child(int pid) {
    char path[64], name[32];
    snprintf(path, sizeof path, "/proc/%d/comm", pid);
    FILE *file = fopen(path, "r");
    if (!file) return 0;
    int python = fgets(name, sizeof name, file) && !strncmp(name, "python", 6);
    fclose(file);
    return python;
}

/* A PID read here is still our waitable child until the next waitpid.
 * Children orphaned later will become visible on the next pass. */
static int sweep(struct selection *keep, int *python) {
    FILE *list = fopen("/proc/thread-self/children", "r");
    if (!list) _exit(125);
    int pid, pending = 0;
    while (fscanf(list, "%d", &pid) == 1) {
        if (pid <= 0 || selected(keep, pid, 0)) continue;
        pending = 1;
        *python |= python_child(pid) ? 1 : 2;
        kill(pid, SIGKILL);
    }
    if (ferror(list)) _exit(125);
    fclose(list);
    return pending;
}

static int collect(pid_t leader, int logfd, int control, const sigset_t *signals) {
    int result = 125, done = 0, reported = 0, python = 0, stopped = 0;
    struct selection keep = {0};
    const struct timespec retry = {0, 100000000};
    for (;;) {
        int status;
        pid_t pid = waitpid(-1, &status, WNOHANG);
        if (pid < 0) {
            if (errno == EINTR) continue;
            if (errno != ECHILD) return 125;
            break;
        }
        if (pid > 0) {
            int code = WIFEXITED(status) ? WEXITSTATUS(status) : -WTERMSIG(status);
            if (logfd >= 0) dprintf(logfd, "%d %d\n", pid, code);
            if (pid == leader) {
                done = 1;
                result = code;
            } else if (!selected(&keep, pid, 1) && done && code == -SIGKILL) {
                if (stopped < INT_MAX) stopped++;
            }
            continue;
        }
        int pending = done && !keep.all && sweep(&keep, &python);
        if (done && !pending && control >= 0 && !reported) {
            dprintf(logfd, "swept %d %d\n", stopped, python);
            reported = 1;
        }
        int sig = sigtimedwait(signals, NULL, pending ? &retry : NULL);
        if (sig < 0 || sig == SIGCHLD) continue;
        if (sig == SIGUSR1 && logfd >= 0) transfer(&keep, control);
        else keep = (struct selection){.cancelled = 1};
        if (!done) kill(leader, sig == SIGINT || sig == SIGTERM ? sig : SIGKILL);
    }
    if (control >= 0 && !reported) dprintf(logfd, "swept %d %d\n", stopped, python);
    if (result < 0) {
        int sig = -result;
        if (sig != SIGKILL) {
            signal(sig, SIG_DFL);
            sigset_t unblocked;
            sigemptyset(&unblocked);
            sigaddset(&unblocked, sig);
            sigprocmask(SIG_UNBLOCK, &unblocked, NULL);
        }
        raise(sig);
        return 128 + sig;
    }
    return result;
}

int main(int argc, char **argv) {
    /* Parent, record, pid notification, selection, interpreter, isolated mode, script. */
    if (argc < 8 || (strcmp(argv[5], FIXTURE_PYTHON) && strcmp(argv[5], "/usr/bin/python3")) ||
        strcmp(argv[6], "-I") || !fixture(argv[7])) return 125;
    int parent = number(argv[1]), logfd = number(argv[2]), notify = number(argv[3]);
    int control = number(argv[4]);
    if (control >= 0 && logfd < 0) return 125;
    sigset_t signals;
    sigemptyset(&signals);
    sigaddset(&signals, SIGCHLD);
    sigaddset(&signals, SIGINT);
    sigaddset(&signals, SIGTERM);
    sigaddset(&signals, SIGUSR1);
    sigaddset(&signals, SIGUSR2);
    if (sigprocmask(SIG_BLOCK, &signals, NULL) ||
        prctl(PR_SET_CHILD_SUBREAPER, 1L) || prctl(PR_SET_PDEATHSIG, SIGUSR2) ||
        getppid() != parent) return 125;
    pid_t owner = getpid(), leader = fork();
    if (leader < 0) return 125;
    if (!leader) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != owner) _exit(125);
        if (logfd >= 0) {
            dprintf(logfd, "claude %d\n", getpid());
            close(logfd);
        }
        if (notify >= 0) close(notify);
        if (control >= 0) close(control);
        sigprocmask(SIG_UNBLOCK, &signals, NULL);
        execv(argv[5], argv + 5);
        _exit(125);
    }
    if (notify >= 0) {
        signal(SIGPIPE, SIG_IGN);
        dprintf(notify, "%d", leader);
        close(notify);
    }
    for (int fd = 0; fd < 3; fd++) close(fd);
    return collect(leader, logfd, control, &signals);
}
