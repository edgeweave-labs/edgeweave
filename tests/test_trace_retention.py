"""Hub trace files are kept by time, not by how many times the Hub restarted.

Before: hub/deploystate.py kept the last LOG_KEEP=7 files (one file per Hub start). A Hub restarted every few hours (releases, crashes)
then kept only about a day, so "24 hours in a row" could not be checked a few hours later. Now: a file is removed only when its last write is
older than the retention period, defined once in hub/deploystate.py (TRACE_KEEP_S, at least 72 hours).
All times are relative to now (no fixed dates)."""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from cli import health
from cli import timeline as tl
from hub import deploystate
from hub.deploystate import StateDir

ROOT = Path(__file__).resolve().parent.parent
NODE = "metalio-1"
H = 3600.0
CHECKIN_EVERY = 15 * 60.0
RESTART_EVERY = 4 * H


def checkin(t, boot):
    value = {"reason": "timer", "reset": "deep_sleep", "boot": boot, "missed": 0, "failures": 0, "offline": False}
    return [
        (t, "auth_ok", {"name": NODE}),
        (t + 0.07, "manifest", {"name": NODE, "board": "b", "boot_id": "%016x" % int(t * 1000)}),
        (t + 0.15, "publish", {"name": NODE, "cap": "sleep", "data": "woke", "value": value, "status": "ACCEPTED"}),
        (t + 0.15, "publish", {"name": NODE, "cap": "battery", "data": "voltage", "value": 4100.0, "status": "ACCEPTED"}),
        (t + 5.0, "link_down", {"name": NODE, "how": "closed"}),
        (t + 5.0, "node_down", {"name": NODE}),
    ]


def write_trace(logs, start, events):
    """One Hub run: file named after its local start time (as new_trace_path names it), t counted from the start, mtime = last write."""
    start = float(int(start))
    p = logs / ("trace-%s.jsonl" % time.strftime("%Y%m%d-%H%M%S", time.localtime(start)))
    rows = [(0.015, "hub_listen", {})] + [(w - start, ev, dict(f)) for w, ev, f in sorted(events, key=lambda x: x[0])]
    last = max(r[0] for r in rows) + 1
    rows.append((last, "hub_stop", {}))
    with open(p, "w") as f:
        for n, (t, ev, extra) in enumerate(rows, 1):
            f.write(json.dumps(dict({"n": n, "t": round(t, 3), "ev": ev, "node_id": "0x00"}, **extra)) + "\n")
    os.utime(p, (start + last, start + last))
    return p


class TraceRetention(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-ret-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = StateDir(self.tmp / "st")
        self.logs = self.state.path / "logs"

    def test_retention_is_by_time_and_at_least_72_hours(self):
        keep = getattr(deploystate, "TRACE_KEEP_S", None)
        self.assertIsInstance(keep, (int, float), "hub/deploystate.py must define TRACE_KEEP_S (seconds), the one place that says how long traces are kept")
        self.assertGreaterEqual(keep, 72 * H)
        self.assertFalse(hasattr(deploystate, "LOG_KEEP"), "retention by file count must be gone, not kept next to the time rule")

    def test_many_restarts_within_the_period_keep_every_file(self):
        now = time.time()
        made = [write_trace(self.logs, now - 70 * H + i * RESTART_EVERY, []) for i in range(17)]   # 17 Hub runs over 70 hours
        self.state.new_trace_path()
        left = sorted(p.name for p in self.logs.glob("trace-*.jsonl"))
        self.assertEqual(left, sorted(p.name for p in made))

    def test_files_last_written_before_the_period_are_removed(self):
        now = time.time()
        keep = getattr(deploystate, "TRACE_KEEP_S", 72 * H)
        old = write_trace(self.logs, now - keep - 10 * H, [])           # last write ~keep+10h ago
        recent = write_trace(self.logs, now - 2 * H, [])
        self.state.new_trace_path()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())

    def test_a_long_running_hub_file_is_kept_while_it_was_written_recently(self):
        now = time.time()
        keep = getattr(deploystate, "TRACE_KEEP_S", 72 * H)
        start = now - keep - 24 * H                                     # started long ago, still written an hour ago
        p = write_trace(self.logs, start, checkin(now - H - 10, 7))
        for i in range(8):
            write_trace(self.logs, now - 0.5 * H + i * 60, [])         # plenty of short runs after it
        self.state.new_trace_path()
        self.assertTrue(p.exists())

    def test_health_and_timeline_still_find_a_checkin_72_hours_old(self):
        # A device checks in every 15 minutes for 75 hours; the Hub restarts every 4 hours; then the Hub starts once more (new_trace_path trims).
        now = time.time()
        first = now - 75 * H
        stamps = [first + k * CHECKIN_EVERY for k in range(int(75 * H / CHECKIN_EVERY))]
        t = first - 60
        while t < now - 60:
            end = min(t + RESTART_EVERY, now - 60)
            evs = [e for i, s in enumerate(stamps) if t + 1 <= s < end - 10 for e in checkin(s, 100 + i // 40)]
            write_trace(self.logs, t, evs)
            t = end + 1
        self.state.new_trace_path()
        since = now - 72 * H
        expected = [s for s in stamps if s >= since]
        earliest = expected[0]
        tline = tl.build(self.logs, NODE, since=since, now=now)
        self.assertAlmostEqual(tline["checkins"][0]["at"], earliest + 0.07, delta=2.0)
        self.assertEqual(tline["checkins"][0]["boot"], 100 + stamps.index(earliest) // 40)
        self.assertLessEqual(tline["trace_from"], since)
        r = health.build(self.state.path, NODE, since, now=now)
        self.assertGreaterEqual(r["checkins"], len(expected) - 20, "health over 72h lost the early check-ins (%d of %d)" % (r["checkins"], len(expected)))

    def test_docs_do_not_promise_a_file_count(self):
        doc = (ROOT / "docs" / "reference" / "production-hub.md").read_text(encoding="utf-8")
        self.assertFalse("the last 7 are kept" in doc, "docs/reference/production-hub.md still says traces are kept by count")


if __name__ == "__main__":
    unittest.main()
