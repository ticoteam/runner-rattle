"""Keep synthetic importer and Close state through one supervised restart."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

assert __debug__
binary = Path(sys.argv[1]).resolve()
supervisor = Path(__file__).resolve().parents[2] / "supervisor.py"
fake = """
import json
from pathlib import Path
import sys
name = sys.argv[1]
phase = Path('mode').read_text()

def ask(op, **body):
    print(json.dumps(dict(op=op, **body)), flush=True)
    answer = json.loads(sys.stdin.readline())
    assert answer['op'] == op
    return answer

if name == 'importers':
    assert not ask('import_cursor', source='google-meet', cursor='wrong')['ok']
    if phase == 'save':
        assert ask('import_cursor', source='zoom', cursor='42')['value'] == '42'
        assert ask('import_phase', source='zoom', external_id='item', phase='imported',
                   meeting_id='meeting')['value'] == 'imported'
    else:
        assert ask('import_cursor', source='zoom')['value'] == '42'
        assert ask('import_phase', source='zoom', external_id='item')['value'] == 'imported'
        assert ask('import_phase', source='zoom', external_id='item', phase='sent')['value'] == 'sent'
elif name == 'close-calls':
    assert not ask('import_phase', source='zoom', external_id='item', phase='wrong')['ok']
    row = dict(resource_type='call', external_id='transcript')
    if phase == 'save':
        assert ask('close_pending', **row, created='2020-01-01', checked='2020-01-02')['ok']
    else:
        pending = ask('close_pending', limit=1)['value']
        assert len(pending) == 1 and pending[0]['external_id'] == 'transcript'
        assert ask('close_pending', **row, remove=True)['value'] is None
        assert ask('close_pending')['value'] == []
else:
    raise AssertionError()
Path(phase + '-' + name).touch()
sys.stdin.read()
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, doc):
        payload = json.dumps(doc).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path.endswith("/runners/importers"):
            self.respond(dict(importers=[dict(source="zoom")]))
        else:
            self.respond([])

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.respond({})


def roundtrip(root, mode):
    (root / "mode").write_text(mode)
    child = subprocess.Popen([sys.executable, supervisor, "--root", root, "--binary", binary, "run"],
                             stdout=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 15
        for name in ["importers", "close-calls"]:
            while not (root / (mode + "-" + name)).exists():
                assert child.poll() is None and time.monotonic() < until, (name, mode)
                time.sleep(0.05)
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert child.returncode == 0


with tempfile.TemporaryDirectory(prefix="runner-rattle-preserve-", dir="/tmp") as tmp:
    root = Path(tmp)
    (root / "fake").mkdir()
    (root / "fake" / "sidejob.py").write_text(fake)
    with HTTPServer(("127.0.0.1", 0), Handler) as hub:
        config = dict(runner_id="sim", projects_dir="bots", url=f"http://127.0.0.1:{hub.server_port}",
                      side_jobs=True, close_assigned=True, synthetic_import_state=True)
        (root / "runner.json").write_text(json.dumps(config))
        server_thread = threading.Thread(target=hub.serve_forever, daemon=True)
        server_thread.start()
        try:
            roundtrip(root, "save")
            roundtrip(root, "load")
        finally:
            hub.shutdown()
            server_thread.join(timeout=5)
print("Services supervised SQLite import cursor, phase and pending Close transcript passed")
