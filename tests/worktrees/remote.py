"""The generated task CLI records progress with a synthetic loopback hub."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from lanes import git
from restart import Endpoint

REPO = "org/product"
TASK = "task-7"
LINK = dict(link_id="link-7", branch="task/added", repo=REPO, path="tasks/t7/product")
LIST = "/api/v2/runners/me/repositories"
ADD = "/api/v2/tasks/task-7/worktrees"
PATCH = "/api/v2/tasks/task-7/links/link-7"


class Service(Endpoint):
    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        hub = self.server
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        key = self.headers.get("Idempotency-Key")
        hub.requests.append((self.command, self.path, key, raw))
        if self.path == LIST:
            access = "read" if hub.mode == "read" else "write"
            return self.answer(dict(configured=True, repositories=[dict(full_name=REPO, access=access)]))
        if self.path == ADD:
            if hub.mode == "wait":
                return self.reply(409, dict(error=dict(code="worktree_limit", detail="No slots",
                                                       wait=dict(id="slot"), retryable=False)))
            if hub.mode == "old":
                return self.reply(404, dict(detail="Not Found"))
            if hub.mode == "gone":
                return self.reply(404, dict(error=dict(code="not_found", detail="Task missing")))
            link = dict(LINK, state="pending", checkout_state="queued", setup_pending=True)
            if hub.mode == "mismatch":
                link["path"] = "tasks/other/checkout"
            return self.answer(link)
        if self.path == PATCH:
            stage = json.loads(raw)["checkout_state"]
            if hub.mode == "deleted":
                return self.reply(404, dict(error=dict(code="not_found", detail="Link missing")))
            if hub.mode == "disconnect":
                self.close_connection = True
                return
            if hub.mode == "busy" or (hub.mode == "setup" and stage == "checkout_ready"):
                return self.reply(503, dict(error=dict(code="unavailable", detail="Try later")))
            return self.answer({})
        self.reply(400, {})

    do_PATCH = do_POST = do_GET


def exercise(binary, supervisor):
    with (tempfile.TemporaryDirectory(prefix="runner-rattle-", dir="/tmp") as folder,
          ThreadingHTTPServer(("127.0.0.1", 0), Service) as hub):
        root = Path(folder)
        base = root / "projects/repos/product"
        base.mkdir(parents=True)
        git(root, "repos/product", "init", "-q", "-b", "main")
        (base / "tracked").write_text("owned")
        git(root, "repos/product", "add", "--", "tracked")
        git(root, "repos/product", "commit", "-qm", "seed")
        head = git(root, "repos/product", "rev-parse", "HEAD").strip()
        config = dict(runner_id="cli", token="synthetic", url=f"http://127.0.0.1:{hub.server_port}",
                      projects_dir="projects", repos={REPO: "projects/repos/product"}, bot="qa", task=TASK,
                      synthetic_worktree_cli=dict(LINK, task_id=TASK, bot="qa", fast_retries=True))
        thread = threading.Thread(target=hub.serve_forever, daemon=True)
        thread.start()
        checkout = root / "projects" / LINK["path"]

        def add(mode, *args, **changes):
            hub.mode, hub.requests = mode, []
            (root / "runner.json").write_text(json.dumps(dict(config, **changes)))
            proc = subprocess.run([sys.executable, supervisor, "--root", root, "--binary", binary,
                                   "worktree", "add", *(args or [REPO])],
                                  capture_output=True, text=True, timeout=15)
            ok = mode == "ok"
            assert proc.returncode == (0 if ok else 1), (mode, proc.returncode)
            assert str(root) not in proc.stdout and not proc.stderr
            result = json.loads(proc.stdout)
            if mode == "missing":
                assert hub.requests == []
            else:
                assert hub.requests[0] == ("GET", LIST, None, b"")
            if mode == "read":
                assert len(hub.requests) == 1
            if mode not in ("missing", "read"):
                method, path, key, raw = hub.requests[1]
                assert (method, path) == ("POST", ADD) and key and json.loads(raw) == dict(repo=REPO)
            for method, path, key, raw in hub.requests[2:]:
                assert (method, path) == ("PATCH", PATCH) and key
                proof = json.loads(raw)
                assert proof["expected_head"] == head and proof["checkout_target"] == head and proof["expected_base"]
                ready = proof["checkout_state"] == "ready"
                assert proof["setup_pending"] != ready and proof["state"] == ("present" if ready else "pending")
            return result if ok else result["error"]

        try:
            assert "bot run" in add("missing", bot="")["detail"]
            error = add("read")
            assert REPO in error["detail"] and "read-only" in error["detail"] and "none" in error["detail"]
            error = add("wait")
            assert error["wait"] == dict(id="slot") and error["status"] == 409 and not error["retryable"]
            assert error["code"] == "worktree_limit" and error["detail"] == "No slots"
            assert len(hub.requests) == 2 and error["operation_id"] == hub.requests[-1][2]
            assert "update" in add("old")["detail"]
            for mode, detail in (("gone", "Task missing"), ("deleted", "Link missing")):
                error = add(mode)
                assert error["detail"] == detail and error["status"] == 404 and error["code"] == "not_found"
                assert not error["retryable"]
            assert "different checkout" in add("mismatch")["detail"] and len(hub.requests) == 2
            for mode in ("busy", "disconnect", "setup"):
                if mode != "setup":
                    assert not checkout.exists()
                error = add(mode)
                assert error["retryable"] and error["code"] == "unavailable"
                assert error["status"] == (0 if mode == "disconnect" else 503)
                assert mode == "disconnect" or error["detail"] == "Try later"
                attempts = hub.requests[3 if mode == "setup" else 2:]
                assert len(attempts) == 4 and len(set(attempts)) == 1
                assert attempts[0][2] == error["operation_id"]
                assert checkout.exists() == (mode == "setup")
            inode = checkout.stat().st_ino
            result = add("ok", "--task", TASK, REPO)
            assert result["state"] == "present" and result["workspace_path"] == "projects/" + LINK["path"]
            stages = [json.loads(req[-1])["checkout_state"] for req in hub.requests[2:]]
            assert stages == ["checkout_ready", "ready"]
            assert checkout.stat().st_ino == inode and (checkout / "tracked").read_text() == "owned"
            assert add("ok")["checkout_state"] == "ready" and len(hub.requests) == 3
            assert checkout.stat().st_ino == inode
        finally:
            hub.shutdown()
            thread.join(2)
    print("loopback worktree add preserved wait and refusals, retried records and resumed setup in place")
