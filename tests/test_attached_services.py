"""Services that belong to the Hub stop with it and come back with it (docs/reference/production-hub.md), and an update that leaves one behind is noticed (tools/service_check.py)."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hub import service
from tests.support import ROOT
from tools import service_check

REF = ROOT / "docs" / "reference"


def unit(path):
    out, section = {}, None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("["):
            section = line.strip("[]")
        elif line and not line.startswith("#"):
            k, _, v = line.partition("=")
            out.setdefault((section, k), []).extend(v.split())
    return out


class UnitTests(unittest.TestCase):
    def test_what_stops_with_the_hub_starts_with_it(self):
        """PartOf carries a stop and a restart, never a start: a unit with PartOf alone stays down after `stop` and `start` of the Hub."""
        found = 0
        for p in sorted(REF.glob("*.service.example")):
            u = unit(p)
            for hub in u.get(("Unit", "PartOf"), []):
                found += 1
                self.assertIn(hub, u.get(("Install", "WantedBy"), []), p.name)
                self.assertIn(hub, u.get(("Unit", "After"), []), p.name)
                self.assertTrue((REF / (hub + ".example")).is_file(), "%s names %s" % (p.name, hub))
        self.assertGreaterEqual(found, 1)

    def test_systemd_listens_to_the_hub_instead_of_counting_seconds(self):
        """How long a stop takes is for the Hub to say (hub/service.py; tests/test_hub_stop.py runs this unit)."""
        for name in ("weave-hub", "weave-ui"):                  # a workbench without a Live Hub has a Hub of its own
            self.assertEqual(unit(REF / (name + ".service.example")).get(("Service", "NotifyAccess")), ["main"], name)

    def test_a_hub_that_says_nothing_has_two_minutes(self):
        """The limit of the unit is for silence: for a Hub that hangs, and for one from before it could speak, which had just this limit. What the Hub asks for at a time is the same."""
        self.assertEqual(unit(REF / "weave-hub.service.example").get(("Service", "TimeoutStopSec")), ["%d" % service.MORE])


class StopTests(unittest.TestCase):
    def test_a_bridge_that_is_told_to_stop_ends_with_0(self):
        """What systemd sees: the real process, SIGTERM, the exit code."""
        code = ("import threading\nfrom link import ble_bridge as bb, ble_bridges as bs\nclass S:\n    def run(self):\n        print('up', flush=True)\n        ev = threading.Event()\n        while not ev.wait(0.05): pass       # 有時限的等：訊號來了一定會在下一個時限醒來處理\n"
                "    def stop_all(self): print('stopped', flush=True)\nclass B:\n    run_forever = S.run\n    def shutdown(self): print('stopped', flush=True)\nimport sys\n"
                "sys.exit(bs.serve(supervisor=S()) if sys.argv[1] == 'all' else bb.run_bridge(B(), True))\n")
        for which in ("all", "one"):
            for sig in (signal.SIGTERM, signal.SIGINT):
                with self.subTest(which, sig=sig):
                    p = subprocess.Popen([sys.executable, "-c", code, which], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    self.assertEqual(p.stdout.readline(), "up\n")
                    p.send_signal(sig)
                    out = p.communicate(timeout=20)[0]
                    self.assertEqual((p.returncode, "stopped" in out), (0, True), out)


class FakeSystemd:
    """Answers list-units, list-unit-files and show from a table of units; `at` changes it at a time."""

    def __init__(self, **units):
        self.t, self.units, self.at = 0.0, {}, []
        for n, state in units.items():
            self.set(n, state)

    def set(self, name, state, pid=10, **kw):
        self.units[name.replace("_", "-") + ".service"] = {"ActiveState": state, "SubState": "running" if state == "active" else state, "Result": "success", "ExecMainStatus": "0",
                                                          "MainPID": str(pid if state == "active" else 0), "NRestarts": "0", "UnitFileState": "enabled", **kw}

    def ctl(self, *args):
        if args[0] == "show":
            return "".join("%s=%s\n" % kv for kv in self.units[args[1]].items())
        return "".join("%s loaded x\n" % n for n, s in self.units.items() if args[0] == "list-unit-files" or s["ActiveState"] != "inactive")

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s
        for when, do in list(self.at):
            if self.t >= when:
                self.at.remove((when, do))
                do()


class CheckTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(d.cleanup)
        self.file, self.said = os.path.join(d.name, "s.json"), []

    def before(self, sd):
        return service_check.before(self.file, service_check.UNITS, ctl=sd.ctl, say=self.said.append)

    def after(self, sd):
        return service_check.after(self.file, wait=30, steady=8, ctl=sd.ctl, say=self.said.append, clock=sd.clock, sleep=sd.sleep)

    def test_all_back(self):
        sd = FakeSystemd(edgeweave_hub="active", edgeweave_bridge="active", edgeweave_old="inactive")
        self.assertEqual(self.before(sd), 0)
        self.assertEqual(json.loads(Path(self.file).read_text())["running"], ["edgeweave-bridge.service", "edgeweave-hub.service"])
        self.assertTrue(any("WARNING" in x and "edgeweave-old" in x for x in self.said))
        sd.set("edgeweave-bridge", "inactive")
        sd.at.append((5.0, lambda: sd.set("edgeweave-bridge", "active", pid=11)))          # it takes a moment
        self.assertEqual(self.after(sd), 0)

    def test_one_that_was_left_behind_is_named(self):
        """What happened: the update stopped the Hub, the bridge went with it, and the list of what to start did not have it."""
        sd = FakeSystemd(edgeweave_hub="active", edgeweave_bridge="active")
        self.before(sd)
        sd.set("edgeweave-bridge", "failed", Result="exit-code", ExecMainStatus="143")
        self.assertEqual(self.after(sd), 1)
        self.assertIn("MISSING edgeweave-bridge.service: failed (failed), result exit-code, exit code 143", self.said)

    def test_one_that_ends_and_starts_again_and_again_is_not_up(self):
        sd = FakeSystemd(edgeweave_hub="active", edgeweave_node="active")
        self.before(sd)
        for i in range(60):
            sd.at.append((i * 3.0, lambda i=i: sd.set("edgeweave-node", "active", pid=100 + i, NRestarts=str(i))))
        self.assertEqual(self.after(sd), 1)
        self.assertTrue(any(x.startswith("DOES NOT STAY UP edgeweave-node.service") for x in self.said), self.said)

    def test_nothing_that_matches_is_an_error_not_a_pass(self):
        self.assertEqual(self.before(FakeSystemd()), 1)
        self.assertFalse(os.path.exists(self.file))


if __name__ == "__main__":
    unittest.main()
