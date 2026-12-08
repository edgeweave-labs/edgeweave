"""weave device health says why a device has no Bluetooth address in the same words as `weave device list` / `show`: one table of reasons (the
dev.ble.why.* texts, cli/mydevices.ble_problem_text), not a second hard-coded copy inside cli/health.py that drifts (it said "the device reported an
address before and not this time" for a device that declared Bluetooth but never had an address)."""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from cli import health, mydevices
from cli.lang import T
from tests.test_timeline import Fixture, at, checkin

HINT = "沒登記藍牙位址，主機不會去找它"


class HealthSameReasons(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "zh-TW"})
        p.start()
        self.addCleanup(p.stop)
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def _health(self, record):
        (Path(self.fx.dir) / "state.json").write_text(json.dumps({"nodes": {"m1": record}}), encoding="utf-8")
        self.fx.trace("09:59:00", checkin(at("10:00:00"), node="m1"))
        return "\n".join(health.render(health.build(self.fx.dir, "m1", at("09:00:00"), now=at("10:30:00"))))

    def test_every_reason_reads_like_the_device_list(self):
        for rec in ({"ble_reported": True},
                    {"ble_problem": {"code": "bad_address"}},
                    {"ble_problem": {"code": "address_taken", "other": "e1", "address": "AA:BB:CC:DD:EE:01"}}):
            text = self._health(rec)
            self.assertIn(HINT, text, rec)
            want = mydevices.ble_problem_text({"ble_problem": rec.get("ble_problem") or {"code": "no_address"}})
            self.assertIn(want, text, rec)

    def test_english_health_follows_the_language_too(self):
        with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en"}):
            text = self._health({"ble_reported": True})
            self.assertIn(T("dev.ble.nohint"), text)
            self.assertIn(T("dev.ble.why.no_address"), text)

    def test_health_keeps_no_copy_of_the_reasons(self):
        src = Path(health.__file__).read_text(encoding="utf-8")
        for copy in ("裝置之前回報過位址", "裝置回報的位址格式不對", "沒登記藍牙位址"):
            self.assertNotIn(copy, src)


if __name__ == "__main__":
    unittest.main()
