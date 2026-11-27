"""weave device list / show: a device that can borrow the host's network over Bluetooth but has no Bluetooth address in the Hub's list says so in plain words
(the host's bridge will not look for it), and a manual address that the device's own report replaced is shown next to the one in use."""
import os
import unittest
from unittest import mock

from cli import mydevices
from cli.report import Report

NOW = 1_800_000_000.0


def dev(name, **kw):
    d = {"name": name, "label": None, "board": "sim-mono-128x64", "kind": "sim", "added": True, "online": False, "sleepy": True, "asleep": True,
         "link": None, "last_seen_at": NOW - 600, "next_wake_at": None, "ble": None, "battery": None, "firmware": None,
         "caps": [{"id": "screen", "kind": "display.scene"}], "apps": [], "removable": True, "why_not": []}
    d.update(kw)
    return d


def lines(fn, *args):
    rep = Report("device", as_json=False)
    said = []
    with mock.patch.object(rep, "say", side_effect=said.append):
        fn(rep, *args)
    return "\n".join(said)


class BleHintTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "zh-TW"})
        p.start()
        self.addCleanup(p.stop)

    def test_show_says_the_host_will_not_look_for_a_device_whose_address_was_refused(self):
        d = dev("c1", ble_problem={"code": "address_taken", "other": "e1", "address": "AA:BB:CC:DD:EE:01"})
        out = lines(mydevices._show, d, NOW)
        self.assertIn("沒登記藍牙位址，主機不會去找它", out)
        self.assertIn("e1", out)

    def test_list_flags_the_device_too(self):
        listing = {"devices": [dev("c1", ble_problem={"code": "no_address"}), dev("e1", ble="AA:BB:CC:DD:EE:01", ble_source="device")],
                   "removed": [], "now": NOW, "retention_days": 30}
        out = lines(mydevices._list, listing, NOW)
        self.assertEqual(out.count("沒登記藍牙位址，主機不會去找它"), 1, out)

    def test_show_marks_the_manual_address_the_device_replaced(self):
        d = dev("e1", ble="AA:BB:CC:DD:EE:02", ble_source="device", ble_manual="AA:BB:CC:DD:EE:01")
        out = lines(mydevices._show, d, NOW)
        self.assertIn("AA:BB:CC:DD:EE:02", out)
        self.assertIn("AA:BB:CC:DD:EE:01", out)
        self.assertIn("裝置自報", out)

    def test_a_device_without_the_ability_or_with_an_address_has_no_hint(self):
        for d in (dev("e1"), dev("e2", ble="AA:BB:CC:DD:EE:03", ble_source="manual")):
            self.assertNotIn("主機不會去找它", lines(mydevices._show, d, NOW))


if __name__ == "__main__":
    unittest.main()
