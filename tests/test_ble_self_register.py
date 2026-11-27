"""A device that reports its own Bluetooth address when it checks in (the optional `ble` of its manifest) is served by the BLE bridge without anyone typing
`weave device ble`: the Hub writes the address into the device's record, the bridge's next read of the list starts a bridge for it.

The check-in is the Hub's real entry point (`Hub.node_up` with a manifest the device sent, after the contract check), so every node_up hook runs as in production.
"""
import unittest

from link import ble_bridges
from tests.support_deploy import C6, EPAPER, FakeWall
from tests.test_hub_devices import DevEnv, run

A1 = "AA:BB:CC:DD:EE:01"
A2 = "AA:BB:CC:DD:EE:02"


def check_in(env, name, **extra):
    """The device `name` checks in again with the same capabilities, plus `extra` manifest fields (e.g. ble=...)."""
    rec = next(r for r in env.hub.registry.values() if r.name == name and r.ep is not None)
    m = {"auth": "", "name": name, "node_id": rec.node_id, "boot_id": rec.boot_id, "board": rec.board,
         "caps": [{"id": c["id"], "kind": c["kind"], "spec": c["spec"], "data": c["data"], "methods": c["methods"]} for c in rec.caps]}
    m.update(extra)
    env.hub.node_up(rec.ep, m)


class FakeBridge:
    def __init__(self, name, addr, stop):
        self.name, self.addr, self.stop = name, addr, stop

    def run_forever(self):
        self.stop.wait()

    def shutdown(self):
        pass


class SelfRegisterTests(unittest.TestCase):
    def test_an_unregistered_device_that_reports_its_address_gets_bridged_on_the_next_round(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                self.assertIsNone((await env.device("e1"))["ble"])
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {})
                check_in(env, "e1", ble="aa:bb:cc:dd:ee:01")
                d = await env.device("e1")
                self.assertEqual(d["ble"], A1)
                self.assertEqual(d.get("ble_source"), "device")
                self.assertIsNone(d.get("ble_problem"))
                self.assertIn(("device_ble", "e1"), [(e["ev"], e.get("node")) for e in env.hub.trace.events])
                listing = await env.listing()
                self.assertEqual(ble_bridges.devices_of(listing), {"e1": A1})
                # the bridge's supervisor, unchanged, starts a worker for it on its next read of the list
                sup = ble_bridges.Supervisor(lambda: ble_bridges.devices_of(listing), FakeBridge, log=lambda *_: None, interval=0.01)
                try:
                    sup.poll()
                    self.assertEqual(sorted(sup.workers), ["e1"])
                    self.assertEqual(sup.workers["e1"].addr, A1)
                finally:
                    sup.stop_all()
        run(go())

    def test_old_firmware_without_an_address_changes_nothing(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                self.assertTrue((await env.dev("ble", node="c1", address=A2))["ok"])
                check_in(env, "e1")
                check_in(env, "c1")
                e1, c1 = await env.device("e1"), await env.device("c1")
                self.assertIsNone(e1["ble"])
                self.assertIsNone(e1.get("ble_problem"))
                self.assertEqual(c1["ble"], A2)
                self.assertEqual(c1.get("ble_source"), "manual")
                self.assertIsNone(c1.get("ble_problem"))
        run(go())

    def test_a_changed_address_replaces_the_old_one_and_survives_a_restart(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                check_in(env, "e1", ble=A1)
                check_in(env, "e1", ble=A2)
                self.assertEqual((await env.device("e1"))["ble"], A2)
                await env.restart()
                await env.add_node("e1", EPAPER)
                self.assertEqual((await env.device("e1"))["ble"], A2)
        run(go())

    def test_the_device_wins_over_a_different_manual_address_and_the_manual_one_is_kept_for_show(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                self.assertTrue((await env.dev("ble", node="e1", address=A1))["ok"])
                check_in(env, "e1", ble=A2)
                d = await env.device("e1")
                self.assertEqual(d["ble"], A2)
                self.assertEqual(d.get("ble_source"), "device")
                self.assertEqual(d.get("ble_manual"), A1)
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {"e1": A2})
        run(go())

    def test_two_devices_reporting_the_same_address_the_second_is_refused_and_says_why(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                check_in(env, "e1", ble=A1)
                check_in(env, "c1", ble=A1.lower())
                e1, c1 = await env.device("e1"), await env.device("c1")
                self.assertEqual(e1["ble"], A1)
                self.assertIsNone(c1["ble"])
                self.assertEqual((c1.get("ble_problem") or {}).get("code"), "address_taken")
                self.assertEqual((c1.get("ble_problem") or {}).get("other"), "e1")
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {"e1": A1})
                # a malformed report is not written either
                check_in(env, "e1", ble="not-an-address")
                self.assertEqual((await env.device("e1"))["ble"], A1)
        run(go())

    def test_a_removed_device_frees_its_address_and_gets_it_back_when_it_joins_again(self):
        async def go():
            async with DevEnv(wall=FakeWall()) as env:
                await env.add_node("e1", EPAPER)
                check_in(env, "e1", ble=A1)
                await env.nodes["e1"].close()
                await env.settle()
                self.assertTrue((await env.dev("remove", node="e1"))["ok"])
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {})
                await env.add_node("e1", EPAPER)
                check_in(env, "e1", ble=A1)
                d = await env.device("e1")
                self.assertEqual(d["ble"], A1)
                self.assertIsNone(d.get("ble_problem"))
                self.assertEqual(ble_bridges.devices_of(await env.listing()), {"e1": A1})
        run(go())


if __name__ == "__main__":
    unittest.main()
