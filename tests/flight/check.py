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


def test_rotation_failure(exe, root):
    folder = Path(root) / "rotation"
    folder.mkdir()
    current = folder / "flight.ndjson"
    older = [folder / f"flight.ndjson.{i}" for i in range(1, 5)]
    # One byte below the limit, so any new record would exceed it.
    size = 10 * 1024 * 1024 - 1
    with current.open("wb") as file:
        file.truncate(size)
    for i in (1, 2, 3):
        older[i].write_text(f"fixture-{i + 1}")
    start = [dict(op="record", phase="start", elapsed_ms=0)] * 2

    def unchanged(why):
        check(current.stat().st_size == size, why + " grew the current file")
        check([p.read_text() for p in older[1:]] == ["fixture-2", "fixture-3", "fixture-4"],
              why + " moved older files")

    older[0].mkdir()
    run(exe, str(folder), start)
    unchanged("blocked rotation")
    check(older[0].is_dir(), "blocked rotation replaced a directory")
    older[0].rmdir()
    # The lock file exists now, so only the renames need directory access.
    # First the .1 slot is free, then every slot is occupied.
    for fill in (False, True):
        if fill:
            older[0].write_text("fixture-1")
        folder.chmod(0o500)
        try:
            run(exe, str(folder), start)
        finally:
            folder.chmod(0o700)
        unchanged("denied rotation")
        check(older[0].exists() == fill, "denied rotation changed the first slot")
    run(exe, str(folder), start)
    check(older[0].stat().st_size == size, "rotation did not resume")
    check([p.read_text() for p in older[1:]] == ["fixture-1", "fixture-2", "fixture-3"],
          "resumed rotation order")
    rows = [json.loads(line) for line in current.read_text().splitlines()]
    check([row["kind"] for row in rows] == ["runner.start"] * 2, "records after resumed rotation")
    check(len(list(folder.glob("flight.ndjson*"))) == 5, "rotation kept more than five files")
    print("PASS failed rotation drops records, keeps history and resumes")


def test_git_verb(exe, root):
    folder = Path(root) / "verbs"
    folder.mkdir()
    place = "/invented/fixture-folder"
    scrub = ["git", "--no-optional-locks", "-c", "core.hooksPath=/invented/hooks", "-c", "core.fsmonitor=false",
             "-c", "safe.directory=" + place, "-C", place, "log", "-p", "--since=invented-argument"]
    cases = [
        (scrub, "log"),
        (["git", "-C", "push", "status"], "status"),
        (["git", "--git-dir", "push", "fetch"], "fetch"),
        (["git", "--git-dir=" + place, "diff", "log"], "diff"),
        (["git", "invented-command", "log"], "other"),
        (["git", "-C"], "other"),
        (["git"], "other"),
    ]
    batch = [dict(op="git", argv=argv, elapsed_ms=2000, ok=True) for argv, _ in cases]
    batch += [dict(op="git", argv=scrub, elapsed_ms=1999, ok=True),
              dict(op="git", argv=scrub, elapsed_ms=5, ok=False)]
    run(exe, str(folder), batch)
    text = (folder / "flight.ndjson").read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    check([row["verb"] for row in rows] == [verb for _, verb in cases] + ["log"], "git verb selection")
    fields = {"v", "ts", "kind", "verb", "ms"}
    check(all(set(row) == fields for row in rows[:-1]), "git row has extra fields")
    check(set(rows[-1]) == fields | {"fault"} and rows[-1]["fault"] == "io", "failed git row")
    check("invented" not in text and "fixture-folder" not in text, "git arguments reached the flight file")
    print("PASS scrub Git records contain only the verb")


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
    repeated, selected, cloud = run(exe, root, [
        dict(op="redact", values=["α1234α1234"], text="α1234α1234α1234"),
        dict(op="git_failure", synthetic_environment=dict(
            TICO_GITHUB_TOKENS=json.dumps([dict(token="fixture-only-label")])),
            stderr="Receiving objects: 80%\rfatal: fixture-only-label denied\nerror: token=sample"),
        dict(op="git_failure",
            stderr="fatal: https://api.invalid/v1?api_key=demo123&page=2 denied\n"
                   "error: X-Api-Key: synthetic-hdr and AKIAIOSFODNN7EXAMPLE\n"
                   "error: -----BEGIN PRIVATE KEY-----\nMIIEow\n-----END PRIVATE KEY-----"),
    ])
    check(repeated == "••••" and selected == "fatal: •••• denied / error: token=••••",
          "overlapping occurrences and synthetic Git diagnostic")
    check(cloud == "fatal: https://api.invalid/v1?api_key=••••&page=2 denied / "
                   "error: X-Api-Key: •••• and •••• / error: ••••",
          "extended credential shapes in git diagnostic")
    print("PASS synthetic grant masking and bounded stderr")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        binary = str(Path(sys.argv[1]).resolve())
        test_record(binary, root)
        test_rotation_failure(binary, root)
        test_git_verb(binary, root)
        test_redaction(binary, root)
