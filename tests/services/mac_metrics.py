"""Synthetic macOS ps, vm_stat and sysctl text through the runner's health controller."""
import json
from pathlib import Path
import subprocess
import sys

assert __debug__
binary = Path(sys.argv[1]).resolve()
minute = 60_000
total = 4_194_304
vm = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                   10.
Pages active:                 99.
Pages inactive:                5.
Pages purgeable:               4.
Pages wired down:             30.
File-backed pages:            60.
Anonymous pages:              50.
Pages occupied by compressor:  6.
"""
swap = "total = 1024.00M  used = 256.00M  free = 768.00M  (encrypted)"
before = """  812     1   20480   1:02.50 /Applications/Claude.app/Contents/MacOS/Claude Helper
  900     1    1024   0:10.00 /opt/bin/worker
  901     1    2048 1-00:00:01 worker
"""
after = """  812     1   20480   1:32.50 /Applications/Claude.app/Contents/MacOS/Claude Helper
  900     1    1024   0:04.00 /opt/bin/worker
  901     1    2048 1-00:00:13 worker
  950     1    1024   0:06.00 /opt/bin/newtool+
  bad     1   90000   9:00.00 invalid
  960     ?   90000   9:00.00 invalid
  961     1      -4   9:00.00 invalid
  962     1   90000      nope invalid
  963     1   90000     9:nan invalid
  964     1

"""


def measure(first="", second="", platform="macos", **changes):
    """Two samples a minute apart: the first only sets the CPU baseline."""
    mac = dict(memsize=f"{total}\n", vm_stat=vm, swapusage=swap)
    mac.update(changes)
    mac = {key: value for key, value in mac.items() if value is not None}
    samples = [dict(at_ms=i * minute, enabled=True, supported=True, active=3, cores=2, loadavg="1 2 3",
                    platform=platform, mac=dict(mac, **({} if ps is None else dict(ps=ps))))
               for i, ps in enumerate([first, second])]
    request = json.dumps(dict(samples=samples, epoch=1_704_067_200)) + "\n"
    start, end = json.loads(subprocess.check_output([binary, "--health"], input=request, text=True, timeout=10))
    assert "performance" not in start and "held" not in end
    row, = end["performance"]["samples"]
    return row, end["load_snapshot"]


def complete():
    row, snapshot = measure(before, after)
    assert row["scope"] == "host" and "memory_scope" not in row and row["active"] == 3
    # Half a core, a fifth and a tenth over two cores. The reused pid 900 adds nothing.
    assert row["cpu"] == 40 and row["cores"] == 2
    assert row["procs"] == [dict(name="ClaudeHelper", cpu=50, mem=20480 * 1024, count=1),
                            dict(name="worker", cpu=20, mem=3072 * 1024, count=2),
                            dict(name="newtool+", cpu=10, mem=1024 * 1024, count=1)]
    assert (row["mem_total"], row["mem_used"]) == (total, 82 * 16384)
    assert (row["load_swap_total"], row["load_swap_used"]) == (1024 << 20, 256 << 20)
    assert "swap_total" not in row and "swap_used" not in row
    assert snapshot == dict(at=1_704_067_260, running_turns=3, cpu_pct=50, mem_pct=32)
    assert "/Applications" not in json.dumps(row)


def pages(name, count):
    rows = [f"{name}: {count}." if line.startswith(name + ":") else line for line in vm.splitlines()]
    assert f"{name}: {count}." in rows
    return "\n".join(rows)


def memory():
    for report, used in [
        (None, 0), ("", 0), ("unreadable", 0),
        (vm.replace(" (page size of 16384 bytes)", ""), 82 * 4096),
        (pages("Pages wired down", "oops"), 52 * 16384),
        (pages("Pages purgeable", 70), 36 * 16384),
        (pages("Anonymous pages", 5000), total),
    ]:
        row, snapshot = measure(vm_stat=report)
        assert (row["mem_total"], row["mem_used"]) == (total, used), report
        assert snapshot["mem_pct"] == round(100 * used / total, 1), report
    for size in [None, "", "unknown", "-1", "0"]:
        row, snapshot = measure(memsize=size)
        assert "mem_total" not in row and "mem_used" not in row and snapshot["mem_pct"] is None, size


def swapping():
    for usage in [None, "", "total = 0.00M  used = 0.00M", "total = 2.00G  used = 1.00M", "total = nanM"]:
        row, _ = measure(swapusage=usage)
        assert not any("swap" in key for key in row), usage
    row, _ = measure(swapusage="total = 1.50M  used = bad")
    assert (row["load_swap_total"], row["load_swap_used"]) == (1_572_864, 0)


def processes():
    for ps in [None, "", "PID PPID RSS TIME COMM\n"]:
        row, _ = measure(before, ps)
        assert row["cpu"] == 0 and row["procs"] == [], ps


def linux():
    row, snapshot = measure(before, after, platform="linux")
    assert "mem_total" not in row and row["procs"] == [] and snapshot["mem_pct"] is None
    assert not any("swap" in key for key in row)


complete()
memory()
swapping()
processes()
linux()
print("Synthetic macOS process, memory, swap, unit and missing-reading checks passed")
