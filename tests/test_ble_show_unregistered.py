"""weave device show: a device with no Bluetooth address and no recorded problem (a device that never reported one, e.g. firmware older than the self-report,
or whose manual address was cleared) explains on its Bluetooth row how it gets one, instead of a bare dash. The Hub cannot tell from such a device whether it can
borrow the host's network over Bluetooth (the contract has no such declaration yet), so `list` and `health` stay quiet about it: only the detail view explains."""
import os
import unittest
from unittest import mock

from cli import mydevices
from tests.test_ble_hint_cli import NOW, dev, lines

NOHINT = "主機不會去找它"


class ShowUnregisteredTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "zh-TW"})
        p.start()
        self.addCleanup(p.stop)

    def test_show_says_how_a_device_without_an_address_gets_one(self):
        out = lines(mydevices._show, dev("metalio-1"), NOW)
        row = next(l for l in out.splitlines() if "藍牙位址" in l)
        self.assertIn("weave device ble metalio-1", row)
        self.assertIn("沒有自報", row)
        self.assertNotIn(NOHINT, out)

    def test_english_too(self):
        with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en"}):
            out = lines(mydevices._show, dev("metalio-1"), NOW)
        row = next(l for l in out.splitlines() if "Bluetooth address" in l)
        self.assertIn("weave device ble metalio-1", row)

    def test_a_device_with_an_address_or_a_problem_has_no_such_line(self):
        for d in (dev("e1", ble="AA:BB:CC:DD:EE:03", ble_source="manual"),
                  dev("c1", ble_problem={"code": "address_taken", "other": "e1", "address": "AA:BB:CC:DD:EE:01"})):
            self.assertNotIn("weave device ble", lines(mydevices._show, d, NOW))

    def test_list_stays_quiet_about_a_device_that_never_reported(self):
        listing = {"devices": [dev("metalio-1")], "removed": [], "now": NOW, "retention_days": 30}
        out = lines(mydevices._list, listing, NOW)
        self.assertNotIn("weave device ble", out)
        self.assertNotIn(NOHINT, out)


if __name__ == "__main__":
    unittest.main()
