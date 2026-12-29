"""Optional second managed Pi barrier for overlap.py, on synthetic Linux hosts."""
import json
import os
from threading import Event
from time import monotonic_ns, sleep

ROLES = ("runner", "supervisor", "reapers", "providers", "hub")


class Stream:
    def __init__(self, ids, paced):
        self.paced = paced
        tag = "p" if paced else ""
        self.expected = {aid: "".join(tag + "%02d:%04d." % (int(aid[-2:]), i) for i in range(2000))
                         for aid in ids}
        self.offset = dict.fromkeys(ids, 0)
        self.uploads = dict.fromkeys(ids, 0)
        self.first, self.last = {}, {}
        self.received = Event()

    def observe(self, aid, row):
        if row["kind"] != "delta":
            return
        now = monotonic_ns()
        self.first.setdefault(aid, now)
        text = row["payload"]["text"]
        pos = self.offset[aid]
        # Arbitrary coalescing is fine. A missing, repeated or reordered
        # fragment, including one borrowed from another attempt, must fail.
        assert text and self.expected[aid].startswith(text, pos), (aid, pos)
        self.offset[aid] += len(text)
        if self.offset[aid] == len(self.expected[aid]):
            self.last[aid] = now
            if self.last.keys() == self.expected.keys():
                self.received.set()

    def check(self, aid, events, final):
        assert len(events) >= 5
        assert events[0]["kind"] == "status"
        assert all(row["kind"] == "delta" for row in events[1:-3])
        assert [row["kind"] for row in events[-3:]] == ["message", "message", "status"]
        assert final == self.expected[aid] and self.offset[aid] == len(final)
        assert all(row["payload"]["text"] == final for row in events[-3:-1])

    def measure(self, home, hub, process, sample, before):
        start = monotonic_ns()
        timeout = 120_000_000_000 + (20_000_000_000 if self.paced else 0)
        (home / "release").touch()
        while not self.received.wait(.05):
            if hub.failure:
                raise hub.failure
            assert process.poll() is None and monotonic_ns() - start < timeout, self.offset
        # Marker writes follow the last emit. Wait for providers, even if
        # the hub managed to receive the last bytes before they wrote it.
        stamps = {aid: home / ("emitted-" + aid) for aid in self.expected}
        while not all(path.is_file() and path.stat().st_size for path in stamps.values()):
            assert process.poll() is None and monotonic_ns() - start < timeout
            sleep(.005)
        with hub.guard:
            after = sample(hub, home, process.pid)
        (home / "settle").touch()
        roles = {}
        for name in ROLES:
            row = roles[name] = {}
            for metric in ("user", "system"):
                key = f"{name}_{metric}_to_barrier_s"
                delta = after[key] - before[key]
                assert delta >= 0
                row[metric + "_s"] = round(delta, 9)
            row["pss_kib_after"] = after[name + "_pss_kib"]
        elapsed = (max(self.last.values()) - start) / 1e9
        latencies, emission = [], []
        for aid, path in stamps.items():
            began, ended, max_late, overdue = json.loads(path.read_text())
            assert start <= began <= ended
            if self.paced:
                assert ended - began >= 1999 * 10_000_000
                assert self.last[aid] - began >= 1999 * 10_000_000
            latencies.append((self.first[aid] - began) / 1000)
            emission.append(dict(elapsed_s=(ended - began) / 1e9, max_late_us=max_late / 1000,
                                 at_least_one_interval_late=overdue))
        assert elapsed > 0 and min(latencies) >= 0
        assert min(self.uploads.values()) > 0
        before.update(stream_roles=roles, stream_deltas=2000 * len(stamps),
                      stream_cadence_ms=10 if self.paced else 0, stream_emission=emission,
                      stream_fragment_bytes=9 if self.paced else 8,
                      stream_delta_uploads=list(self.uploads.values()),
                      stream_first_us=latencies, stream_elapsed_s=elapsed,
                      stream_second_scan_ms=after["scan_ms"], ticks_per_s=os.sysconf("SC_CLK_TCK"))
