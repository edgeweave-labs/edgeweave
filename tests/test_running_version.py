"""tools/running_version.py: the version to go back to is the one that runs, not the one in the checkout, and it is said only when it is certain."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hub import deploystate
from tests.support import ROOT
from tools import running_version

COMMIT = "a" * 40
LIVE = {"mode": "production", "pid": 7, "platform": {"commit": COMMIT, "describe": COMMIT[:8], "dirty": False}}


class RunningVersionTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(d.cleanup)
        self.file = Path(d.name) / "hub.json"

    def test_it_says_what_the_process_of_the_unit_noted_at_its_start(self):
        self.file.write_text(json.dumps(LIVE))
        self.assertEqual(running_version.running(self.file, 7), (COMMIT, None))

    def test_what_is_not_certain_is_not_said(self):
        for name, info, pid, word in (
                ("another process has written the file", {**LIVE, "pid": 8}, 7, "not of this Hub"),
                ("the Hub of a workbench", {**LIVE, "mode": "ui"}, 7, "not of this Hub"),
                ("the unit is down", LIVE, 0, "does not run"),
                ("no git", {**LIVE, "platform": {"commit": "unknown"}}, 7, "does not know"),
                ("a Hub that did not note it", {"mode": "production", "pid": 7}, 7, "does not know"),
                ("changed files", {**LIVE, "platform": {**LIVE["platform"], "dirty": True}}, 7, "not committed")):
            with self.subTest(name):
                self.file.write_text(json.dumps(info))
                commit, why = running_version.running(self.file, pid)
                self.assertIsNone(commit)
                self.assertIn(word, why)

    def test_a_copy_of_the_file_runs_alone(self):
        """An update asks the old version with the tool of the new one."""
        copy = self.file.with_name("copy.py")
        shutil.copy(ROOT / "tools" / "running_version.py", copy)
        r = subprocess.run([sys.executable, "-I", str(copy), "edgeweave-test-no-such-unit", "--state-dir", str(self.file.parent)], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("not certain", r.stderr)
        self.assertEqual(running_version.HUB_FILE, deploystate.HUB_FILE)

    def test_after_a_start_it_waits_until_the_hub_is_up(self):
        now = [0.0]

        def sleep(s):
            now[0] += s
            if now[0] > 3:
                self.file.write_text(json.dumps(LIVE))
        ask = lambda wait: running_version.ask(self.file, lambda: 7, wait, clock=lambda: now[0], sleep=sleep)      # noqa: E731
        self.assertIsNone(ask(1)[0])
        self.assertEqual(ask(10), (COMMIT, None))


if __name__ == "__main__":
    unittest.main()
