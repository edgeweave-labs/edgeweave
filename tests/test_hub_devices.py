"""hub.devices: the list of my devices, rename, remove (undoable for a while) and restore, on a production Hub with a state directory."""
import asyncio
import unittest

import contract
from hub.devices import RETENTION_DAYS, Devices
from hub.nodehealth import node_dir
from tests.support_deploy import C6, EPAPER, FakeWall, ProdEnv


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


class DevEnv(ProdEnv):
    """A production Hub with hub.devices mounted the way `weave hub --production` does it."""

    async def _boot(self):
        await super()._boot()
        self.devices = Devices(self.deployer)
        self.control.extensions["devices"] = self.devices

    async def dev(self, method, timeout=30, **args):
        return await self.tool.rpc(self.tool.hub_id, "devices", method, args, timeout=timeout)

    async def listing(self):
        return await self.dev("list")

    async def device(self, name):
        return next((d for d in (await self.listing())["devices"] if d["name"] == name), None)


def conforms(case, method, result):
    spec = contract.load()["capabilities"]["hub.devices"]["methods"][method]["result"]
    case.assertEqual(set(result) - set(spec), set(), "%s answers with fields the contract does not list" % method)
    for k, t in spec.items():
        if not t.endswith("?"):
            case.assertIn(k, result, "%s misses %s" % (method, k))


class ContractTests(unittest.TestCase):
    def test_hub_devices_is_a_contract_capability(self):
        c = contract.load()["capabilities"]["hub.devices"]
        self.assertEqual(c["permission"], "control")
        self.assertEqual(sorted(c["methods"]), ["ble", "list", "pair", "remove", "rename", "restore", "sim_add", "sim_remove", "sim_wake", "unpair"])


class ListTests(unittest.TestCase):
    def test_every_known_device_is_listed_with_its_state(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                r = await env.listing()
                self.assertEqual(set(r), set(contract.load()["capabilities"]["hub.devices"]["methods"]["list"]["result"]))
                names = [d["name"] for d in r["devices"]]
                self.assertEqual(sorted(names), ["c1", "e1"])
                e1 = await env.device("e1")
                self.assertEqual((e1["kind"], e1["added"], e1["online"], e1["label"]), ("sim", True, True, None))
                self.assertEqual(e1["board"], EPAPER)
                self.assertIn("display.scene", [c["kind"] for c in e1["caps"]])
                self.assertEqual(e1["apps"], [])
                self.assertEqual(r["removed"], [])
                self.assertEqual(r["retention_days"], RETENTION_DAYS)
        run(go())

    def test_firmware_version_is_read_from_online_devices_and_remembered(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                d = await env.device("e1")
                self.assertEqual(d["firmware"]["version"], "sim-0")
                await env.nodes["e1"].close()
                await env.settle()
                d = await env.device("e1")
                self.assertFalse(d["online"])
                self.assertEqual(d["firmware"]["version"], "sim-0")          # the last version it told us
        run(go())

    def test_the_last_battery_value_is_remembered_after_the_device_goes_away(self):
        async def go():
            async with DevEnv() as env:
                n = await env.add_node("e1", EPAPER)
                self.assertIsNone((await env.device("e1"))["battery"])
                self.assertEqual(await env.tool.rpc(n.client.node_id, "sim", "inject", {"cap": "battery", "value": 87}), {"ok": True})
                await env.settle()
                self.assertEqual((await env.device("e1"))["battery"]["value"], 87)
                await env.nodes["e1"].close()
                await env.settle()
                self.assertEqual((await env.device("e1"))["battery"]["value"], 87)
        run(go())

    def test_a_device_nobody_added_is_marked_not_added(self):
        async def go():
            from hub.client import Client
            from tests.support_deploy import TOKEN
            async with DevEnv() as env:
                plain = Client("plain", "x-board", [{"id": "screen", "kind": "display.scene", "data": {}, "methods": ["show", "snapshot"],
                                                     "spec": {"width": 20, "height": 20, "palette": ["white", "black"], "font_tiers": ["small"],
                                                              "max_elements": 4, "max_mask_bytes": 50, "refresh": "fast", "sleepy": False}}], TOKEN)
                await plain.connect("127.0.0.1", env.hub.port)
                env.extra_clients.append(plain)
                await env.settle()
                self.assertEqual(((await env.device("plain"))["kind"], (await env.device("plain"))["added"]), ("unknown", False))
                await env.call("register_node", node="plain", kind="device")
                self.assertTrue((await env.device("plain"))["added"])
        run(go())


class RenameTests(unittest.TestCase):
    def test_rename_sets_a_label_and_keeps_the_id(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                r = await env.dev("rename", node="e1", name="  Kitchen frame ")
                conforms(self, "rename", r)
                self.assertTrue(r["ok"])
                d = await env.device("e1")
                self.assertEqual((d["name"], d["label"]), ("e1", "Kitchen frame"))
                self.assertIn("device_renamed", [e["ev"] for e in env.hub.trace.events])
                back = await env.dev("rename", node="e1", name="")            # empty = its own name again
                self.assertTrue(back["ok"])
                self.assertIsNone((await env.device("e1"))["label"])
        run(go())

    def test_rename_is_refused_for_bad_names_and_unknown_devices(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                await env.dev("rename", node="e1", name="Frame")
                self.assertEqual((await env.dev("rename", node="c1", name="frame"))["code"], "name_taken")       # case-insensitive, against labels
                self.assertEqual((await env.dev("rename", node="c1", name="E1"))["code"], "name_taken")          # and against ids
                self.assertEqual((await env.dev("rename", node="c1", name="x" * 41))["code"], "bad_name")
                self.assertEqual((await env.dev("rename", node="c1", name="a\nb"))["code"], "bad_name")
                self.assertEqual((await env.dev("rename", node="nobody", name="x"))["code"], "no_such_device")
                self.assertTrue((await env.dev("rename", node="e1", name="Frame"))["ok"])                        # its own label again is fine
                self.assertIsNone((await env.device("c1"))["label"])
        run(go())

    def test_a_label_survives_a_hub_restart(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.dev("rename", node="e1", name="Frame")
                await env.restart()
                await env.add_node("e1", EPAPER)
                self.assertEqual((await env.device("e1"))["label"], "Frame")
        run(go())

    def test_arguments_are_checked_by_the_contract(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                with self.assertRaises(Exception):
                    await env.dev("rename", node="e1")                         # name is required
        run(go())


class BleTests(unittest.TestCase):
    """hub.devices.ble: the Bluetooth address the BLE bridge reaches a device at, kept in the device's record (the bridge reads it from `list`)."""

    def test_an_address_is_normalised_listed_and_cleared(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                self.assertIsNone((await env.device("e1"))["ble"])
                r = await env.dev("ble", node="e1", address="  aa:bb:cc:dd:ee:0f ")
                conforms(self, "ble", r)
                self.assertTrue(r["ok"])
                self.assertEqual(r["device"]["ble"], "AA:BB:CC:DD:EE:0F")
                self.assertEqual((await env.device("e1"))["ble"], "AA:BB:CC:DD:EE:0F")
                self.assertIn("device_ble", [e["ev"] for e in env.hub.trace.events])
                for empty in ({}, {"address": ""}, {"address": "  "}):
                    await env.dev("ble", node="e1", address="AA:BB:CC:DD:EE:0F")
                    self.assertTrue((await env.dev("ble", node="e1", **empty))["ok"])
                    self.assertIsNone((await env.device("e1"))["ble"])
        run(go())

    def test_bad_addresses_unknown_devices_and_an_address_that_is_taken(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                for bad in ("AA:BB:CC", "ZZ:BB:CC:DD:EE:FF", "AABBCCDDEEFF", "AA-BB-CC-DD-EE-FF"):
                    self.assertEqual((await env.dev("ble", node="e1", address=bad))["code"], "bad_address", bad)
                self.assertEqual((await env.dev("ble", node="nobody", address="AA:BB:CC:DD:EE:FF"))["code"], "no_such_device")
                self.assertTrue((await env.dev("ble", node="e1", address="AA:BB:CC:DD:EE:FF"))["ok"])
                self.assertEqual((await env.dev("ble", node="c1", address="aa:bb:cc:dd:ee:ff"))["code"], "address_taken")
                self.assertTrue((await env.dev("ble", node="e1", address="AA:BB:CC:DD:EE:FF"))["ok"])        # its own again is fine
                self.assertIsNone((await env.device("c1"))["ble"])
        run(go())

    def test_a_device_that_was_only_paired_can_have_an_address(self):
        async def go():
            async with DevEnv() as env:
                self.assertTrue((await env.dev("pair", node="metalio-9"))["ok"])
                self.assertTrue((await env.dev("ble", node="metalio-9", address="AA:BB:CC:DD:EE:01"))["ok"])
        run(go())

    def test_an_address_survives_a_hub_restart(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.dev("ble", node="e1", address="AA:BB:CC:DD:EE:FF")
                await env.restart()
                await env.add_node("e1", EPAPER)
                self.assertEqual((await env.device("e1"))["ble"], "AA:BB:CC:DD:EE:FF")
        run(go())


class RemoveTests(unittest.TestCase):
    def test_an_online_device_cannot_be_removed(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                r = await env.dev("remove", node="e1")
                conforms(self, "remove", r)
                self.assertEqual((r["ok"], r["code"]), (False, "online"))
                self.assertFalse((await env.device("e1"))["removable"])
                self.assertEqual((await env.device("e1"))["why_not"], ["online"])
        run(go())

    def test_remove_and_restore_round_trip(self):
        async def go():
            async with DevEnv(wall=FakeWall()) as env:
                await env.add_node("old", EPAPER)
                await env.dev("rename", node="old", name="Old service")
                await env.nodes["old"].close()
                await env.settle()
                health = node_dir(env.state_path, "old")
                health.mkdir(parents=True)
                (health / "resets.jsonl").write_text('{"boot": 1}\n')
                self.assertTrue((await env.device("old"))["removable"])
                r = await env.dev("remove", node="old")
                self.assertTrue(r["ok"], r)
                self.assertGreater(r["restorable_until"], env.wall())
                # gone from my devices and from the deploy view, its records moved out of the way
                self.assertIsNone(await env.device("old"))
                self.assertNotIn("old", [n["name"] for n in (await env.call("nodes"))["nodes"]])
                self.assertFalse(health.exists())
                listing = await env.listing()
                self.assertEqual([(x["name"], x["label"]) for x in listing["removed"]], [("old", "Old service")])
                self.assertIn("device_removed", [e["ev"] for e in env.hub.trace.events])
                # undo
                back = await env.dev("restore", node="old")
                conforms(self, "restore", back)
                self.assertTrue(back["ok"], back)
                d = await env.device("old")
                self.assertEqual((d["label"], d["board"]), ("Old service", EPAPER))
                self.assertEqual((await env.listing())["removed"], [])
                self.assertEqual((health / "resets.jsonl").read_text(), '{"boot": 1}\n')
        run(go())

    def test_a_removal_survives_a_hub_restart_and_expires_after_the_retention(self):
        async def go():
            wall = FakeWall()
            async with DevEnv(wall=wall) as env:
                await env.add_node("old", EPAPER)
                await env.nodes["old"].close()
                await env.settle()
                self.assertTrue((await env.dev("remove", node="old"))["ok"])
                await env.restart()
                self.assertEqual([x["name"] for x in (await env.listing())["removed"]], ["old"])
                wall.advance((RETENTION_DAYS - 1) * 86400)
                self.assertEqual([x["name"] for x in (await env.listing())["removed"]], ["old"])      # still restorable
                wall.advance(2 * 86400)
                self.assertEqual((await env.listing())["removed"], [])
                r = await env.dev("restore", node="old")
                self.assertEqual((r["ok"], r["code"]), (False, "not_removed"))
                self.assertNotIn("old", env.deployer.data.get("removed_nodes", {}))
        run(go())

    def test_a_device_that_apps_are_installed_on_cannot_be_removed(self):
        async def go():
            async with DevEnv() as env:
                env.repo.show_app("clock", "tick")
                await env.add_node("e1", EPAPER)
                self.assertTrue((await env.deploy("clock", ["e1"]))["ok"])
                await env.nodes["e1"].close()
                await env.settle()
                r = await env.dev("remove", node="e1")
                self.assertEqual((r["ok"], r["code"]), (False, "in_use"))
                self.assertIn("clock", r["message"])
                self.assertEqual([a["app"] for a in (await env.device("e1"))["apps"]], ["clock"])
        run(go())

    def test_the_apps_on_a_device_carry_their_own_version_and_the_install_date(self):
        async def go():
            from tests.support_deploy import SHOW_LUA, SHOW_TOML
            async with DevEnv() as env:
                env.repo.commit("clock", "clock: one", toml='version = "1.3"\n' + SHOW_TOML % "clock", lua=SHOW_LUA % ("tick", "tick"))
                env.repo.show_app("plain", "tick")                              # no version in its app.toml
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                self.assertTrue((await env.deploy("clock", ["e1"]))["ok"])
                self.assertTrue((await env.deploy("plain", ["c1"]))["ok"])
                apps = {a["app"]: a for a in (await env.device("e1"))["apps"] + (await env.device("c1"))["apps"]}
                self.assertEqual(apps["clock"]["app_version"], "1.3")
                self.assertIsNone(apps["plain"]["app_version"])
                self.assertGreater(apps["clock"]["deployed_at"], 0)
                self.assertEqual((await env.status("clock"))["app_version"], "1.3")           # hub.deploy status says it too
                self.assertEqual(apps["clock"]["short"], (await env.status("clock"))["short"])
        run(go())

    def test_remove_unknown_and_restore_unknown(self):
        async def go():
            async with DevEnv() as env:
                self.assertEqual((await env.dev("remove", node="nobody"))["code"], "no_such_device")
                self.assertEqual((await env.dev("restore", node="nobody"))["code"], "not_removed")
        run(go())

    def test_a_removed_device_that_comes_back_shows_up_as_not_added(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.nodes["e1"].close()
                await env.settle()
                await env.dev("remove", node="e1")
                await env.add_node("e1", EPAPER)                                  # it connects again by itself
                self.assertTrue((await env.device("e1")) is not None)
                r = await env.dev("restore", node="e1")                           # restoring merges with what it told us since
                self.assertTrue(r["ok"], r)
        run(go())


if __name__ == "__main__":
    unittest.main()
