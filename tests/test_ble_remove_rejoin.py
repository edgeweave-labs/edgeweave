"""A device that was removed and then joins again (or is restored) keeps the one rule of Bluetooth addresses: an address belongs to at most one device, and the
only writer is hub/devices.py `_set_ble`. Restore must not bring back an address that another device took while the first one was away; the device that
comes back says why it has none (address_taken, naming the holder) instead of two devices sharing one address and the bridge serving only one of them."""
import unittest

from link import ble_bridges
from tests.support_deploy import C6, EPAPER, FakeWall
from tests.test_ble_self_register import A1, A2, check_in
from tests.test_hub_devices import DevEnv, run


async def remove(env, name):
    await env.nodes[name].close()
    await env.settle()
    r = await env.dev("remove", node=name)
    assert r["ok"], r


class RemoveRejoinTests(unittest.TestCase):
    def test_while_removed_another_device_takes_the_address_and_the_returning_device_says_who_has_it(self):
        async def go():
            async with DevEnv(wall=FakeWall()) as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                check_in(env, "e1", ble=A1)
                await remove(env, "e1")
                check_in(env, "c1", ble=A1)
                self.assertEqual((await env.device("c1"))["ble"], A1)
                await env.add_node("e1", EPAPER)
                check_in(env, "e1", ble=A1)
                e1 = await env.device("e1")
                self.assertIsNone(e1["ble"])
                self.assertEqual((e1.get("ble_problem") or {}).get("code"), "address_taken")
                self.assertEqual((e1.get("ble_problem") or {}).get("other"), "c1")
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {"c1": A1})
        run(go())

    def test_restore_does_not_bring_back_an_address_another_device_holds_now(self):
        async def go():
            async with DevEnv(wall=FakeWall()) as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                self.assertTrue((await env.dev("ble", node="e1", address=A1))["ok"])
                await remove(env, "e1")
                self.assertTrue((await env.dev("ble", node="c1", address=A1))["ok"])
                self.assertTrue((await env.dev("restore", node="e1"))["ok"])
                listing = await env.listing()
                holders = [d["name"] for d in listing["devices"] if d.get("ble") == A1]
                self.assertEqual(holders, ["c1"], listing["devices"])
                e1 = next(d for d in listing["devices"] if d["name"] == "e1")
                self.assertEqual((e1.get("ble_problem") or {}).get("code"), "address_taken")
                self.assertEqual((e1.get("ble_problem") or {}).get("other"), "c1")
                self.assertEqual(ble_bridges.devices_of(listing), {"c1": A1})
        run(go())

    def test_restore_brings_a_free_address_back_and_the_bridge_serves_it(self):
        async def go():
            async with DevEnv(wall=FakeWall()) as env:
                await env.add_node("e1", EPAPER)
                self.assertTrue((await env.dev("ble", node="e1", address=A2))["ok"])
                await remove(env, "e1")
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {})
                self.assertTrue((await env.dev("restore", node="e1"))["ok"])
                d = await env.device("e1")
                self.assertEqual(d["ble"], A2)
                self.assertIsNone(d.get("ble_problem"))
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {"e1": A2})
        run(go())


if __name__ == "__main__":
    unittest.main()
