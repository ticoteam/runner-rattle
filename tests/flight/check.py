"""Synthetic diagnostics. Print no paths, recorded lines or grant values."""
import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, quote_plus


def check(ok, why):
    if not ok:
        raise AssertionError(why)


def run(exe, root, batch, enabled=True):
    lines = "".join(json.dumps(dict(req, state_dir=root)) + "\n" for req in batch)
    proc = subprocess.run([exe, "--flight"], input=lines, text=True, capture_output=True,
                          cwd=root, timeout=20, env=dict(HOME=root, TICO_FLIGHT_RECORDER=str(int(enabled))))
    check(proc.returncode == 0, "flight process failed")
    rows = [json.loads(line) for line in proc.stdout.splitlines()]
    check(len(rows) == len(batch), "flight process lost a response")
    return rows


def test_record(exe, root):
    path = Path(root) / "flight.ndjson"
    summary = dict(op="summary", args=["summary", "--since", "1.5h"])
    batch = [dict(op="record", phase=phase, elapsed_ms=ms, attempt="a") for phase, ms in [
        ("claimed", 0), ("started", 100), ("first_text", 200), ("first_text", 300),
        ("claude_result", 500), ("claude_result", 700), ("completed", 900), ("complete", 1200),
    ]]
    run(exe, root, batch, enabled=False)
    check(not path.exists(), "disabled recorder wrote data")
    prior = Path(root) / "flight.ndjson.1"
    now = int(time.time())
    prior.write_text("broken\n" + "\n".join(json.dumps(row) for row in [
        dict(v=1, ts=now - 10000, kind="runner.start"),
        dict(v=1, ts=now - 10, kind="runner.start"),
        dict(v=1, ts=now - 10, kind="runner.process", turns=3, dropped=2, rss_bytes=3 << 20),
    ]) + "\n")
    batch.extend([
        dict(op="record", phase="internal-marker", elapsed_ms=3000, attempt="a"),
        dict(op="heartbeat", elapsed_ms=999, ok=True),
        dict(op="heartbeat", elapsed_ms=50, tries=2, ok=False),
        dict(op="heartbeat", elapsed_ms=1000, tries=1, ok=True),
        dict(op="git", verb="internal-marker", elapsed_ms=2000, ok=True),
        dict(op="git", verb="status", elapsed_ms=1999, ok=True),
        summary,
        dict(op="summary", args=["summary", "--since", "-4d"]),
    ])
    report, invalid = run(exe, root, batch)[-2:]
    check(invalid is None, "invalid window accepted")
    check(path.stat().st_mode & 0o077 == 0, "flight file is accessible to other users")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    check(len(rows) == 4, "wrong threshold or row count")
    check(rows[0]["phases"]["first_text"] == 200 and rows[0]["phases"]["claude_result"] == 700,
          "incorrect first and last observations")
    check("internal-marker" not in path.read_text() and root not in report, "private metadata leaked")
    for label in ["Runner starts: 1", "Turns: 1", "first_text -> claude_result: 0.5s max",
                  "Slow or failed heartbeats: 2 (1 failed", "Slow git commands: 1", "Dropped records: 2"]:
        check(label in report, "missing report aggregate")
    # Sparse old files avoid a large fixture. The writer only inspects their sizes.
    with path.open("ab") as file:
        file.truncate(10 * 1024 * 1024)
    run(exe, root, [dict(op="record", phase="start", elapsed_ms=0)])
    check(prior.stat().st_size == 10 * 1024 * 1024 and path.stat().st_size < 1024, "rotation")
    print("PASS flight thresholds, summaries, rotation and permissions")


def test_redaction(exe, root):
    value = "sample α+/🌲"
    forms = [value, quote(value, safe=""), quote_plus(value), json.dumps(value)[1:-1]]
    for encoding in ("utf-16-le", "utf-16-be"):
        raw = value.encode(encoding)
        forms.extend([raw.decode("latin-1"), raw.decode("utf-8", "replace")])
    for encoder in (base64.b64encode, base64.urlsafe_b64encode):
        encoded = encoder(value.encode()).decode()
        forms.extend([encoded, encoded.rstrip("=")])
    requests = [dict(op="redact", values=["test:" + value], text="(" + form + ")") for form in forms]
    requests += [
        dict(op="redact", values=["fixture-123", "fixture-123-more"], text="fixture-123-more fixture-123"),
        dict(op="redact", values=["localhost", "abc"], text="localhost abc"),
        dict(op="tail", values=[value], text=("old\n" * 240) + "α" * 5000 + value),
    ]
    results = run(exe, root, requests)
    check(all(v == "(••••)" for v in results[:-3]), "encoded grant was not masked")
    check(results[-3] == "•••• ••••" and results[-2] == "localhost abc", "longest match or exclusions")
    tail = results[-1]
    check(tail.endswith("••••") and len(tail.splitlines()) == 200 and len(tail.encode()) <= 65536, "stderr bounds")
    codes = [str(510000 + i) for i in range(32)]
    typed = run(exe, root, [
        dict(op="redact", synthetic_code_masks=[" 671234 ", "67890", "67x123", "１２３４５６"],
             text="α671234β 6712349 0671234 671234 67890 67x123 １２３４５６"),
        dict(op="redact", synthetic_code_masks=codes + [codes[0], "888888"],
             text="510000 510001 510031 888888"),
        dict(op="redact", values=["ab56"], synthetic_login_masks=["ab78", "cd9", "αβγδ"],
             text="ab56 ab78 cd9 αβγδ"),
        dict(op="redact", values=["prefix-long", "long-suffix"], text="prefix-long-suffix"),
    ])
    check(typed == ["α••••β 6712349 0671234 •••• 67890 67x123 １２３４５６",
                    "•••• 510001 •••• ••••", "ab56 •••• cd9 ••••", "••••"], "typed mask boundaries")
    print("PASS whole ASCII codes, last 32 distinct codes, short logins and overlapping values")
    repeated, selected = run(exe, root, [
        dict(op="redact", values=["α1234α1234"], text="α1234α1234α1234"),
        dict(op="git_failure", synthetic_environment=dict(
            TICO_GITHUB_TOKENS=json.dumps([dict(token="fixture-only-label")])),
            stderr="Receiving objects: 80%\rfatal: fixture-only-label denied\nerror: token=sample"),
    ])
    check(repeated == "••••" and selected == "fatal: •••• denied / error: token=••••",
          "overlapping occurrences and synthetic Git diagnostic")
    print("PASS synthetic grant masking and bounded stderr")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        binary = str(Path(sys.argv[1]).resolve())
        test_record(binary, root)
        test_redaction(binary, root)
