"""Synthetic browser launch settings and Preferences files. No browser is started."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

URL = "http://127.0.0.1:8181/"
PAGES = [dict(url=URL, elements=[])]
AGENT = ("--user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/156.0.0.0 Safari/537.36")
LINUX = dict(platform="linux", version_output="Chromium 156.0.8078.79 fixture\n")
PROFILE = "fixture-browsers/bot_1/profile"


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def request(root, launch, commands, synthetic="1"):
    row = dict(op="browser", pages=PAGES, commands=commands)
    if launch is not None:
        row["launch"] = launch
    result = subprocess.run([binary, "--integrations"], input=json.dumps(row) + "\n", cwd=root, text=True,
                            capture_output=True, timeout=15, env=dict(HOME=str(root), TICO_SYNTHETIC=synthetic))
    check(result.returncode == 0, "integration process failed")
    return json.loads(result.stdout)


def opening(profile="bot_1", **fields):
    return dict(id="open", verb="open", profile=profile, args=dict(url=URL), **fields)


def start(root, launch):
    reply = request(root, launch, [opening()])["results"][0]
    check(reply["ok"] and reply["page"] == 0, "profile did not open")
    return reply["launch"]


def settings():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        bare = start(root, LINUX)
        args = bare["args"]
        for flag in [f"--user-data-dir={PROFILE}", "--remote-debugging-pipe", "--no-first-run",
                     "--no-default-browser-check", "--disable-search-engine-choice-screen",
                     "--window-size=1440,900",
                     "--password-store=basic", "--headless=new", AGENT]:
            check(args.count(flag) == 1, f"missing or repeated {flag}")
        base = "fixture-browsers/bot_1/xdg"
        check(bare["env"] == dict(XDG_CONFIG_HOME=f"{base}/config", XDG_CACHE_HOME=f"{base}/cache"),
              "private Linux folders")
        for name in [*bare["env"].values(), PROFILE]:
            check((root / name).is_dir() and (root / name).stat().st_mode & 0o777 == 0o700, "folder mode")
        check(bare["version"] == "156.0.8078.79", "printed version")

        unknown = start(root, dict(platform="linux", version_output="unknown"))
        check("--headless=new" in unknown["args"] and unknown["version"] is None, "unknown version")
        check(not any("user-agent" in arg for arg in unknown["args"]), "guessed user agent")

        shown = start(root, dict(LINUX, display=":101"))
        check(shown["env"]["DISPLAY"] == ":101", "display label")
        plist = ("<dict><key>CFBundleName</key><string>Demo</string>"
                 "<key>CFBundleShortVersionString</key><string>142.0.7444.60</string></dict>")
        mac = start(root, dict(platform="macos", plist=plist, proxy="http://127.0.0.1:21001"))
        check(mac["version"] == "142.0.7444.60" and mac["env"] == {}, "Mac settings")
        check("--password-store=basic" not in mac["args"], "Linux flag on a Mac")
        check("--proxy-server=http://127.0.0.1:21001" in mac["args"], "loopback proxy")
        for row in (shown, mac):
            check(not any("headless" in arg or "user-agent" in arg for arg in row["args"]), "windowed settings")
        for proxy in ("http://a b", "http://example.invalid:8080"):
            refused = start(root, dict(LINUX, proxy=proxy))
            check(not any("proxy" in arg for arg in refused["args"]), "proxy beyond loopback")
        for row in (bare, unknown, shown, mac):
            for banned in ("remote-debugging-port", "no-sandbox", "enable-automation", "--lang"):
                check(not any(banned in arg for arg in row["args"]), f"unexpected {banned}")
    print("PASS synthetic browser launch settings")


def preferences():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        path = root / PROFILE / "Default/Preferences"
        check(start(root, LINUX)["preferences"] == "created", "new preferences")
        clean = dict(exit_type="Normal", exited_cleanly=True)
        check(json.loads(path.read_text()) == dict(profile=clean), "new profile chose a startup page")
        check(path.stat().st_mode & 0o777 == 0o600, "preferences mode")

        crashed = dict(profile=dict(exit_type="Crashed", exited_cleanly=False, name="é \"x\""),
                       protection=dict(macs=dict(session=dict(restore_on_startup="4A7F0C2E9B"))),
                       session=dict(restore_on_startup=5), counter=2**70)
        path.write_text(json.dumps(crashed))
        check(start(root, LINUX)["preferences"] == "repaired", "crashed preferences")
        expected = dict(crashed, profile=dict(crashed["profile"], **clean))
        check(json.loads(path.read_text()) == expected, "unrelated preferences changed")
        check([p.name for p in path.parent.iterdir()] == ["Preferences"], "temporary file left")

        for raw in (json.dumps(expected, indent=2), '{"session": {}}', '{"profile": []}', "[]", "not json"):
            path.write_text(raw)
            check(start(root, LINUX)["preferences"] == "unchanged" and path.read_text() == raw,
                  "preferences rewritten without need")
        outside = root / "outside"
        outside.write_text(json.dumps(crashed))
        path.unlink()
        path.symlink_to(outside)
        check(start(root, LINUX)["preferences"] == "unchanged" and path.is_symlink(), "linked preferences")
        check(json.loads(outside.read_text()) == crashed, "write through a link")
    print("PASS synthetic session preferences")


def stale_lock():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        profile = root / PROFILE
        profile.mkdir(parents=True)
        lock = profile / "SingletonLock"
        socket = profile / "SingletonSocket"
        cookie = profile / "SingletonCookie"
        outside = root / "untouched"
        outside.write_bytes(b"fixture draft")
        socket.symlink_to(outside)
        cookie.symlink_to(outside)

        # Establish the pin's non-browser owner without inspecting other processes.
        with subprocess.Popen([binary, "--integrations"], cwd=root, text=True,
                              env=dict(HOME=str(root), TICO_SYNTHETIC="1"),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            lock.symlink_to(f"host-{proc.pid}")
            query = dict(op="browser", pages=PAGES, launch=LINUX, commands=[opening()])
            reply, _ = proc.communicate(json.dumps(query) + "\n", timeout=15)
        check(proc.returncode == 0 and json.loads(reply)["results"][0]["ok"], "runner lock not cleared")
        check(not any(p.is_symlink() for p in (lock, socket, cookie)), "stale link retained")
        check(outside.read_bytes() == b"fixture draft", "followed a singleton link")

        def refused():
            row = request(root, LINUX, [opening()])["results"][0]
            check(row.get("code") == "profile_busy", "ambiguous lock accepted")

        for target in [f"fixture-{os.getpid()}", "host-1", "host-a", "../host-2", "foreign-23"]:
            lock.symlink_to(target)
            refused()
            check(str(lock.readlink()) == target, "ambiguous lock removed")
            lock.unlink()
        lock.write_bytes(b"not a link")
        refused()
        check(lock.read_bytes() == b"not a link", "regular lock replaced")
        lock.unlink()
        # Use only the process we just waited for. A regular sibling
        # blocks the whole group, including a previously checked symlink.
        lock.symlink_to(f"fixture-{proc.pid}")
        socket.symlink_to(outside)
        cookie.write_bytes(b"draft")
        refused()
        check(lock.is_symlink() and socket.is_symlink() and cookie.read_bytes() == b"draft",
              "partially cleared an ambiguous group")
        cookie.unlink()
        start(root, LINUX)
        check(not socket.is_symlink() and not lock.is_symlink(), "gone child lock retained")
        check(outside.read_bytes() == b"fixture draft", "target changed")
    print("PASS stale synthetic profile links, live owner and ambiguous sibling controls")


def boundaries():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        for launch in (dict(platform="other"), dict(LINUX, display="host:1"), []):
            check(request(root, launch, [opening()]).get("code") == "invalid_launch", "invalid settings")
        reply = request(root, None, [opening()])["results"][0]
        check(reply == dict(ok=True, page=0), "launch settings are optional")
        reply = request(root, LINUX, [opening()], synthetic="0")["results"][0]
        check(reply["code"] == "launch_unavailable", "synthetic gate")
        check(request(root, LINUX, [opening("../bot")])["results"][0]["code"] == "invalid_profile", "profile name")
        check(not list(root.iterdir()), "refused request wrote files")

        close = dict(id="close", verb="close", profile="bot_1")
        rows = request(root, LINUX, [opening(), opening(), close, opening()])["results"]
        check(["launch" in row for row in rows] == [True, False, False, True], "one launch per open profile")
        check(rows[3]["launch"]["preferences"] == "unchanged", "clean reopen")

        # A profile that cannot be prepared must not evict an open one.
        (root / "elsewhere").mkdir()
        (root / "fixture-browsers/linked").symlink_to(root / "elsewhere", target_is_directory=True)
        commands = [opening(f"case_{i}", at_ms=i) for i in range(8)]
        commands += [opening("linked", at_ms=9), dict(id="read", verb="read", profile="case_0", at_ms=10)]
        output = request(root, LINUX, commands)
        check(output["results"][8]["code"] == "profile_unavailable", "linked profile folder")
        check(output["results"][9]["ok"] and output["open"] == 8, "failed launch evicted a page")
        check(not list((root / "elsewhere").iterdir()), "write through a linked folder")
    print("PASS synthetic launch boundaries")


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    settings()
    preferences()
    stale_lock()
    boundaries()
