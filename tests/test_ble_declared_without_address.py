"""A device that declares it can reach the host over Bluetooth but has no fixed address to give (its manifest carries `ble` as an empty text) is a device
the host's BLE bridge will never look for: the Hub records that as the problem `no_address`, so `weave device list` (and health, which reads the same
rule, hub/devices.ble_state) says "沒登記藍牙位址，主機不會去找它". Before, the empty report went down the malformed-address path and was recorded as
`bad_address` ("the address the device reported is malformed"), which is the wrong reason; a device that says nothing (`ble` omitted: older firmware or a
device without Bluetooth) still gets no hint at all.

Everything goes through the Hub's real manifest path (CBOR payload -> contract check -> node_up hooks)."""
import os
import unittest
from unittest import mock

from cli import mydevices
from contract import cbor
from link import message as M
from tests.support_deploy import EPAPER
from tests.test_ble_hint_cli import NOW, lines
from tests.test_hub_devices import DevEnv, run
from tests.test_manifest_ble_contract4 import manifest_of

A1 = "AA:BB:CC:DD:EE:01"
HINT = "沒登記藍牙位址，主機不會去找它"


def report(env, name, **extra):
    rec, m = manifest_of(env, name, contract_version=4, **extra)
    return env.hub._republish_manifest(rec.ep, cbor.dumps(m))


class DeclaredWithoutAddress(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "zh-TW"})
        p.start()
        self.addCleanup(p.stop)

    def test_an_empty_report_is_no_address_not_a_malformed_address(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                self.assertEqual(report(env, "e1", ble=""), M.ACK_ACCEPTED)
                d = await env.device("e1")
                self.assertIsNone(d["ble"])
                self.assertEqual((d.get("ble_problem") or {}).get("code"), "no_address", d.get("ble_problem"))
                out = lines(mydevices._list, await env.listing(), NOW)
                self.assertEqual(out.count(HINT), 1, out)
                self.assertNotIn("格式不對", out)
        run(go())

    def test_a_device_reported_address_that_turns_empty_is_dropped_and_flagged(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                report(env, "e1", ble=A1)
                self.assertEqual((await env.device("e1"))["ble"], A1)
                report(env, "e1", ble="")
                d = await env.device("e1")
                self.assertIsNone(d["ble"])
                self.assertEqual((d.get("ble_problem") or {}).get("code"), "no_address", d.get("ble_problem"))
        run(go())

    def test_a_typed_address_survives_an_empty_report(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.dev("ble", node="e1", address=A1)
                report(env, "e1", ble="")
                d = await env.device("e1")
                self.assertEqual(d["ble"], A1)
                self.assertEqual(d.get("ble_source"), "manual")
                self.assertIsNone(d.get("ble_problem"))
        run(go())

    def test_a_device_that_says_nothing_gets_no_hint(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                report(env, "e1")
                d = await env.device("e1")
                self.assertIsNone(d["ble"])
                self.assertIsNone(d.get("ble_problem"))
                self.assertNotIn(HINT, lines(mydevices._list, await env.listing(), NOW))
        run(go())


if __name__ == "__main__":
    unittest.main()
