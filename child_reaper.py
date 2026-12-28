"""Linux subreaper for one supervised fake child, isolated from every other turn."""
import ctypes
import os
import signal
import sys

# Blocked by the launching thread before exec. A stop racing spawn stays pending.
MASK = {signal.SIGCHLD, signal.SIGINT, signal.SIGTERM, signal.SIGUSR1, signal.SIGUSR2}
PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36


def prctl(action, value):
    if ctypes.CDLL(None).prctl(action, value, 0, 0, 0) != 0:
        os._exit(125)


def record(fd, key, value):
    if fd >= 0:
        os.write(fd, f"{key} {value}\n".encode("ascii"))


def collect(leader, status):
    # This process has exactly one child at launch. Every further child is
    # adopted by this subreaper from that same fake provider. No host scan.
    children = f"/proc/self/task/{os.getpid()}/children"
    code = None
    keep = False
    while True:
        try:
            pid, raw = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid:
            result = os.waitstatus_to_exitcode(raw)
            record(status, pid, result)
            if pid == leader:
                code = result
            continue
        if code is not None and not keep:
            # Pids here remain our waitable children until the next waitpid.
            # Repeat for grandchildren adopted when their parent terminates.
            with open(children, "rb") as stream:
                for child in stream.read().split():
                    try:
                        os.kill(int(child), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        if code is not None and not keep:
            received = signal.sigtimedwait(MASK, .1)
            if received is None:
                continue
            event = received.si_signo
        else:
            event = signal.sigwait(MASK)
        if event == signal.SIGCHLD:
            continue
        keep = event == signal.SIGUSR1 and status >= 0
        if code is None:
            forward = event if event in (signal.SIGTERM, signal.SIGINT) else signal.SIGKILL
            try:
                os.kill(leader, forward)
            except ProcessLookupError:
                pass
    return 1 if code is None else code


def main():
    if os.environ.get("TICO_SYNTHETIC") != "1" or not sys.platform.startswith("linux"):
        return 125
    parent, status, notify = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    script = sys.argv[4]
    folder = os.path.dirname(script)
    root = os.path.dirname(folder)
    if (os.path.dirname(root) != "/tmp" or not root.startswith("/tmp/runner-rattle-")
            or folder != os.path.join(root, "fake") or os.path.realpath(script) != script
            or os.stat(root).st_uid != os.getuid() or os.stat(root).st_mode & 0o077):
        return 125
    signal.pthread_sigmask(signal.SIG_BLOCK, MASK)
    prctl(PR_SET_CHILD_SUBREAPER, 1)
    prctl(PR_SET_PDEATHSIG, signal.SIGUSR2)
    if os.getppid() != parent:
        return 125
    owner = os.getpid()
    leader = os.fork()
    if leader == 0:
        prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
        if os.getppid() != owner:
            os._exit(125)
        record(status, "claude", os.getpid())
        if status >= 0:
            os.close(status)
        if notify >= 0:
            os.close(notify)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, MASK)
        os.execv(sys.executable, [sys.executable, "-I", *sys.argv[4:]])
    if notify >= 0:
        os.write(notify, str(leader).encode("ascii"))
        os.close(notify)
    # The helper never holds open a provider pipe.
    for fd in (0, 1, 2):
        os.close(fd)
    result = collect(leader, status)
    if result < 0:
        signo = -result
        if signo != signal.SIGKILL:
            signal.signal(signo, signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signo})
        os.kill(os.getpid(), signo)
    return result


if __name__ == "__main__":
    os._exit(main())
