"""Synthetic page outlines and downloads. Files stay in temporary folders; no browser or network is used."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

URL = "http://127.0.0.1:8181/"
LAUNCH = dict(platform="linux")
DOWNLOADS = "fixture-browsers/bot_1/downloads"
CUT = "… (the page goes on: scroll, or read again after acting)"


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def command(verb, profile="bot_1", name=None, **args):
    return dict(id=name or verb, verb=verb, profile=profile, args=args)


def start(root, pages, commands, launch=LAUNCH, **fields):
    row = dict(op="browser", pages=pages, commands=commands, **fields)
    if launch is not None:
        row["launch"] = launch
    process = subprocess.Popen([binary, "--integrations"], cwd=root, text=True, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=dict(HOME=str(root), TICO_SYNTHETIC="1"))
    process.stdin.write(json.dumps(row) + "\n")
    process.stdin.flush()
    return process


def finish(process):
    try:
        output, _ = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    check(process.returncode == 0, "integration process failed")
    return json.loads(output)["results"]


def request(root, pages, commands, **fields):
    return finish(start(root, pages, commands, **fields))


def offer(name, **fields):
    return dict(role="button", download=dict(name=name, text="a,b\n", **fields))


def files_page(*elements):
    return [dict(url=URL, elements=list(elements))]


OPEN = command("open", url=URL)
READ = command("read")
DOWNLOAD = command("download")


def click(number):
    return command("click", ref=f"e{number}")


def outlines():
    items = [
        dict(k="h", l=1, s="Order supplies"),
        dict(k="t", s="Quantity"),
        dict(k="e", r=1, role="textbox", name="Quantity", ph="how many", st=["number", "required"], v="12"),
        dict(k="e", r=2, role="textbox", name="Pass phrase", st=["password", "filled"]),
        dict(k="t", s="Pass phrase"),
        dict(k="e", r=3, role="select", name="Size", v="M", opts=["S", "M"], more=3),
        dict(k="e", r=4, role="link", name='The "small" print', to=URL + "terms"),
        dict(k="f", host="frame.invalid"),
        dict(k="new", s="unknown item"),
    ]
    pages = [dict(url=URL, title="Shop", outline=dict(items=items, cut=False)),
             dict(url=URL + "terms", outline=dict(items=[], cut=False))]
    with TemporaryDirectory() as folder:
        rows = request(folder, pages, [OPEN, READ, click(4), READ, click(1)], launch=None)
        check(not list(Path(folder).iterdir()), "outline read wrote files")
    check(rows[1]["text"].split("\n") == [
        f"Shop — {URL}",
        "# Order supplies",
        '[e1] textbox "Quantity" (number, required) placeholder "how many" = "12"',
        '[e2] textbox "Pass phrase" (password, filled)',
        '[e3] select "Size" = "M" options: "S", "M" (+3 more)',
        f'[e4] link "The \\"small\\" print" -> {URL}terms',
        "[frame] frame.invalid",
    ], "outline lines")
    check([e["ref"] for e in rows[1]["elements"]] == ["e1", "e2", "e3", "e4"], "outline references")
    check(rows[2]["page"] == 1, "outline link")
    check(rows[3]["text"] == f"(no title) — {URL}terms\n(the page shows nothing yet)", "empty page")
    check(rows[4]["code"] == "stale_ref", "reference on an empty page")
    print("PASS synthetic page outline")


def truncation():
    items = [dict(k="t", s=f"line {i} é of a long list") for i in range(3000)]
    pages = [dict(url=URL, title="Long", outline=dict(items=items, cut=False))]
    with TemporaryDirectory() as folder:
        shown = request(folder, pages, [OPEN, READ], launch=None)[1]["text"]
        pages[0]["outline"] = dict(items=items[:1], cut=True)
        early = request(folder, pages, [OPEN, READ], launch=None)[1]["text"]
    size = len(shown.encode())
    check(29_800 < size <= 30_000, f"outline size {size}")
    lines = shown.split("\n")
    check(lines[-1] == CUT, "cut note")
    check(lines[1:-1] == [item["s"] for item in items[:len(lines) - 2]], "outline cut inside a line")
    check(early == f"Long — {URL}\n{items[0]['s']}\n{CUT}", "script cut")
    print("PASS synthetic outline truncation")


def selection():
    pages = files_page(offer("next.pdf", running=True))
    with TemporaryDirectory() as folder:
        root = Path(folder)
        process = start(root, pages, [OPEN, READ, click(1), DOWNLOAD])
        try:
            downloads = root / DOWNLOADS
            partial = downloads / "next.pdf.crdownload"
            deadline = time.monotonic() + 10
            while not partial.exists():
                check(time.monotonic() < deadline and process.poll() is None, "partial file missing")
                time.sleep(0.02)
            check(downloads.stat().st_mode & 0o777 == 0o700, "downloads folder mode")
            now = time.time()
            for name, age in (("old.csv", 60), ("new.csv", 30), (".hidden", 0)):
                (downloads / name).write_text(name)
                os.utime(downloads / name, (now - age, now - age))
            (root / "outside").write_text("outside")
            (downloads / "linked.csv").symlink_to(root / "outside")
            (downloads / "folder.csv").mkdir()
            time.sleep(0.4)
            check(process.poll() is None, "reply before the running download ended")
            os.utime(partial, (now + 5, now + 5))
            partial.rename(downloads / "next.pdf")
        except BaseException:
            process.kill()
            process.wait()
            raise
        reply = finish(process)[3]
        check(reply == dict(ok=True, text="next.pdf", file=dict(name="next.pdf", size=4)), "finished download")
    print("PASS synthetic download wait and selection")


def waiting():
    pages = files_page(offer("done.csv"), offer("slow.csv", running=True), offer("done.csv"), offer("../up.csv"))
    with TemporaryDirectory() as folder:
        root = Path(folder)
        rows = request(root, pages, [OPEN, DOWNLOAD])
        check(rows[1]["code"] == "no_download" and "pending" not in rows[1], "empty session")

        began = time.monotonic()
        rows = request(root, pages, [OPEN, READ, click(2), DOWNLOAD], download_wait_ms=300)
        check(rows[3]["code"] == "browser_timeout" and "pending" not in rows[3], "unfinished download")
        check(time.monotonic() - began >= 0.3, "download wait was skipped")

        # After the wait an older finished file is better than nothing.
        rows = request(root, pages, [OPEN, READ, click(1), click(2), DOWNLOAD], download_wait_ms=300)
        check(rows[4]["ok"] and rows[4]["file"]["name"] == "done.csv", "finished file after the wait")

        rows = request(root, pages, [OPEN, DOWNLOAD, READ, click(1), DOWNLOAD, click(3), click(4),
                                     command("close"), OPEN, DOWNLOAD])
        check(rows[1]["code"] == "no_download", "file from an earlier session")
        check(rows[4]["ok"], "finished download")
        check(rows[5]["code"] == "download_failed", "existing file replaced")
        check(rows[6]["code"] == "invalid_download", "download name")
        check(rows[9]["code"] == "no_download", "file kept after reopening")
        check(not list(root.rglob("up.csv")), "file outside the downloads folder")
    print("PASS synthetic download waiting and sessions")


def boundaries():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        rows = request(root, files_page(offer("done.csv")), [OPEN, READ, click(1), DOWNLOAD], launch=None)
        check([row.get("code") for row in rows[2:]] == ["external_helper_unavailable"] * 2, "no launch settings")
        check(not list(root.iterdir()), "files without launch settings")

        # The size is checked before reading. A sparse file takes no space.
        process = start(root, files_page(offer("big.bin", running=True)), [OPEN, READ, click(1), DOWNLOAD])
        try:
            partial = root / DOWNLOADS / "big.bin.crdownload"
            deadline = time.monotonic() + 10
            while not partial.exists():
                check(time.monotonic() < deadline and process.poll() is None, "partial file missing")
                time.sleep(0.02)
            time.sleep(0.4)  # The runner checks the size of what it wrote.
            os.truncate(partial, 50_000_001)
            partial.rename(partial.with_suffix(""))
        except BaseException:
            process.kill()
            process.wait()
            raise
        check(finish(process)[3]["code"] == "too_large", "download size")

        downloads = root / DOWNLOADS
        (downloads / "big.bin").unlink()
        downloads.rmdir()
        (root / "elsewhere").mkdir()
        (root / "elsewhere/kept").write_text("kept")
        downloads.symlink_to(root / "elsewhere", target_is_directory=True)
        rows = request(root, files_page(), [OPEN, DOWNLOAD])
        check([row["code"] for row in rows] == ["profile_unavailable", "session_lost"], "linked downloads folder")
        check([p.name for p in (root / "elsewhere").iterdir()] == ["kept"], "change through a link")
    print("PASS synthetic download boundaries")


def service():
    """The scheduler runs the same commands and must keep ticking while a file is unfinished."""
    def tick(ms):
        return dict(op="tick", at_ms=ms)

    def answer(tag, body, child="svc-optional"):
        return dict(id=child, op="answer", tag=tag, status=200, body=body)

    def run(root, running):
        config = dict(synthetic_browser=True, runner_id="sim", projects_dir="bots", synthetic_integrations=dict(
            pages=files_page(offer("done.csv", running=running)), browser_launch=LAUNCH))
        commands = [OPEN, READ, click(1), DOWNLOAD]
        events = [tick(0), answer("commands", dict(commands=commands))]
        for i, entry in enumerate(commands[:-1]):
            events += [tick(i + 1), answer("report", {}, f"svc-optional-browser-{entry['id']}")]
        # The last tick is past the download wait and before the command expires.
        events += [tick(10), tick(25_000)]
        began = time.monotonic()
        result = subprocess.run([binary, "--services"], input=json.dumps(dict(config=config, events=events)) + "\n",
                                cwd=root, text=True, capture_output=True, timeout=15,
                                env=dict(HOME=str(root), TICO_SYNTHETIC="1"))
        check(result.returncode == 0, "service process failed")
        check(time.monotonic() - began < 10, "download blocked the scheduler")
        states = json.loads(result.stdout)["states"]
        if running:
            key = "browser-report-" + DOWNLOAD["id"]
            check(not any(a.get("key") == key for state in states[:-1] for a in state["actions"]),
                  "scheduler reported before download deadline")
        actions = [a for state in states for a in state["actions"]]
        reports = [a for a in actions if a.get("key", "").startswith("browser-report-")]
        check([a["key"] for a in reports] == [f"browser-report-{c['id']}" for c in commands], "one report each")
        check(all(a["body"]["ok"] for a in reports[:-1]), "commands before the download")
        return reports[-1]["body"]

    with TemporaryDirectory(prefix="runner-rattle-files-", dir="/tmp") as folder:
        shown = run(folder, False)
        check(shown["ok"] and shown["text"] == "done.csv", "scheduled download")
        late = run(folder, True)
        check(not late["ok"] and late["error"] == "browser_timeout", "scheduled unfinished download")
    print("PASS scheduled synthetic downloads")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    outlines()
    truncation()
    selection()
    waiting()
    boundaries()
    service()
