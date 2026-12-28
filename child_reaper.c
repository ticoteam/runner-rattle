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

/* A PID read here is still our waitable child until the next waitpid.
 * Children orphaned later will become visible on the next pass. */
static void sweep(void) {
    FILE *list = fopen("/proc/thread-self/children", "r");
    if (!list) _exit(125);
    int pid;
    while (fscanf(list, "%d", &pid) == 1)
        if (pid > 0) kill(pid, SIGKILL);
    fclose(list);
}

static int collect(pid_t leader, int logfd, const sigset_t *signals) {
    int result = 125, done = 0, keep = 0;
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
            }
            continue;
        }
        if (done && !keep) sweep();
        int sig = sigtimedwait(signals, NULL, done && !keep ? &retry : NULL);
        if (sig < 0 || sig == SIGCHLD) continue;
        keep = sig == SIGUSR1 && logfd >= 0;
        if (!done) kill(leader, sig == SIGINT || sig == SIGTERM ? sig : SIGKILL);
    }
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
    /* Parent, record fd, job pid fd, interpreter, isolated mode, approved script, arguments. */
    if (argc < 7 || (strcmp(argv[4], FIXTURE_PYTHON) && strcmp(argv[4], "/usr/bin/python3")) ||
        strcmp(argv[5], "-I") || !fixture(argv[6])) return 125;
    int parent = number(argv[1]), logfd = number(argv[2]), notify = number(argv[3]);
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
        sigprocmask(SIG_UNBLOCK, &signals, NULL);
        execv(argv[4], argv + 4);
        _exit(125);
    }
    if (notify >= 0) {
        signal(SIGPIPE, SIG_IGN);
        dprintf(notify, "%d", leader);
        close(notify);
    }
    for (int fd = 0; fd < 3; fd++) close(fd);
    return collect(leader, logfd, &signals);
}
