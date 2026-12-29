"""A fresh group of HTTP handlers for each supervisor run on one fixture port."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
import sys
import threading


class Fixture(ThreadingHTTPServer):
    def process_request(self, request, client_address):
        # Keep every handler until the runner exits, including threads
        # responding to a final asynchronous heartbeat during shutdown.
        thread = threading.Thread(target=self.process_request_thread, args=(request, client_address))
        thread.start()
        self.handlers.append(thread)

    def handle_error(self, request, client_address):
        self.errors.append(type(sys.exc_info()[1]).__name__)
        super().handle_error(request, client_address)

    @contextmanager
    def serving(self, case):
        self.case, self.handlers, self.errors = case, [], []
        self.stopping, self.exited = threading.Event(), threading.Event()
        self.answered_heartbeat = threading.Event()
        serving = threading.Thread(target=self.serve_forever, args=(.02,))
        serving.start()
        try:
            yield
        finally:
            self.shutdown()
            serving.join(timeout=5)
            assert not serving.is_alive()
            for handler in self.handlers:
                handler.join(timeout=12)
                assert not handler.is_alive(), (case, "handler stuck")
            assert not self.errors, (case, self.errors)

    @contextmanager
    def run(self, args, case, env=None):
        with self.serving(case):
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, env=env)
            try:
                yield proc
                assert proc.poll() is None, (case, "premature supervisor exit")
                self.stopping.set()
            finally:
                proc.terminate()
                assert proc.wait(timeout=10) == 0, case
                self.exited.set()


class ReplyHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, row, code=200):
        data = json.dumps(row).encode()
        hub = self.server
        heartbeat = self.command == "POST" and self.path == "/api/v2/runners/heartbeat"
        try:
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            if (heartbeat and hub.answered_heartbeat.is_set() and hub.stopping.is_set()
                    and hub.exited.wait(10)):
                print("Stopped with pending POST runners/heartbeat", hub.case, flush=True)
                return False
            routes = ("runners/heartbeat", "jobs/claim", "runner-claude-logins", "runner-logins",
                      "runner-subscription-refreshes", "runner-harness-actions", "runners/assignments")
            route = next((name for name in routes if self.path == "/api/v2/" + name), "other")
            raise AssertionError((hub.case, self.command, route, "unexpected client disconnect"))
        if heartbeat:
            hub.answered_heartbeat.set()
        return True
