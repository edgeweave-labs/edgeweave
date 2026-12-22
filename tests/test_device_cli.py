"""weave device list | show | rename | remove | restore against a real Live Hub process (the devices are fake devices in the test process).
Words come from the catalogs: English by default, Traditional Chinese with EDGEWEAVE_LANG=zh-TW."""
import asyncio
import json
import os
import shutil
import tempfile
import unittest

from tests.fake_device.node import FakeDevice
from tests import test_deploy_cli as T
from tests.support import build

EPAPER = "waveshare-esp32-s3-epaper-1.54g"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 180))


async def weave(*args, state, lang="en", stdin=None):
    env = {**T.ENV, "EDGEWEAVE_LANG": lang}
    p = await asyncio.create_subprocess_exec(*T.WEAVE, *args, "--state-dir", str(state), env=env, stdin=asyncio.subprocess.DEVNULL,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(p.communicate(), 120)
    return p.returncode, out.decode(), err.decode()


class MyDevicesCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-mydev-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_list_show_rename_remove_restore(self):
        async def go():
            state = self.tmp + "/state"
            prod = await T.Prod(state).start()
            node = None
            try:
                node = FakeDevice(EPAPER, "old-1", prod.info["token"])
                await node.connect("127.0.0.1", prod.info["port"])
                await asyncio.sleep(0.6)
                # list
                code, out, _ = await weave("device", "list", state=state)
                self.assertEqual(code, 0, out)
                self.assertIn("My devices (1)", out)
                self.assertIn("old-1", out)
                self.assertIn("Online", out)
                code, out, _ = await weave("--json", "device", "list", state=state)
                data = json.loads(out)
                self.assertEqual([d["name"] for d in data["devices"]], ["old-1"])
                self.assertEqual(data["devices"][0]["firmware"]["version"], "sim-0")
                # the same words in Traditional Chinese
                code, out, _ = await weave("device", "list", state=state, lang="zh-TW")
                self.assertIn("我的裝置（1）", out)
                self.assertIn("線上", out)
                # rename (several words are one name), by id and by name
                code, out, _ = await weave("device", "rename", "old-1", "Hall", "frame", state=state)
                self.assertEqual(code, 0, out)
                self.assertIn("old-1 is now called Hall frame", out)
                code, out, _ = await weave("device", "show", "hall FRAME", state=state)
                self.assertEqual(code, 0, out)
                self.assertIn("Hall frame  (old-1)", out)
                code, out, _ = await weave("device", "rename", "old-1", "", state=state)
                self.assertIn("shows its own name again", out)
                # the Bluetooth address of a device behind the BLE bridge
                code, out, _ = await weave("device", "ble", "old-1", "aa:bb:cc:dd:ee:ff", state=state)
                self.assertEqual(code, 0, out)
                self.assertIn("old-1 connects through the BLE bridge at AA:BB:CC:DD:EE:FF", out)
                code, out, _ = await weave("device", "show", "old-1", state=state)
                self.assertIn("AA:BB:CC:DD:EE:FF", out)
                code, out, _ = await weave("device", "ble", "old-1", "nonsense", state=state)
                self.assertEqual(code, 1)
                self.assertIn("looks like AA:BB:CC:DD:EE:FF", out)
                code, out, _ = await weave("device", "ble", "old-1", state=state)
                self.assertIn("no longer serves old-1", out)
                code, out, _ = await weave("device", "show", "nobody", state=state)
                self.assertEqual(code, 1)
                self.assertIn("No device called nobody", out)
                # an online device cannot be removed
                code, out, _ = await weave("device", "remove", "old-1", "--yes", state=state)
                self.assertEqual(code, 1)
                self.assertIn("It is connected right now", out)
                # it goes away -> remove needs --yes, then restore
                await node.close()
                node = None
                await asyncio.sleep(0.6)
                code, out, _ = await weave("device", "remove", "old-1", state=state)
                self.assertEqual(code, 1)
                self.assertIn("--yes", out)
                code, out, _ = await weave("device", "remove", "old-1", "--yes", state=state)
                self.assertEqual(code, 0, out)
                self.assertIn("was removed", out)
                code, out, _ = await weave("device", "list", state=state)
                self.assertIn("Removed devices that can still be restored (1)", out)
                self.assertNotIn("My devices", out)
                code, out, _ = await weave("device", "undo-remove", "old-1", state=state, lang="zh-TW")
                self.assertEqual(code, 0, out)
                self.assertIn("old-1 已復原", out)
                code, out, _ = await weave("device", "list", state=state)
                self.assertIn("My devices (1)", out)
            finally:
                if node is not None:
                    await node.close()
                await prod.stop()
        run(go())

    def test_host_services_are_listed_apart_from_my_devices(self):
        """A device without a screen (a host service) is not one of "my devices": the same split as the workbench's Devices page."""
        async def go():
            state = self.tmp + "/state"
            prod = await T.Prod(state).start()
            nodes = []
            try:
                for board, name in ((EPAPER, "old-1"), ("host-services", "home-node")):
                    n = FakeDevice(board, name, prod.info["token"])
                    await n.connect("127.0.0.1", prod.info["port"])
                    nodes.append(n)
                await asyncio.sleep(0.6)
                code, out, _ = await weave("device", "list", state=state)
                self.assertEqual(code, 0, out)
                mine, _, services = out.partition("Host services (1)")
                self.assertIn("My devices (1)", mine)
                self.assertIn("old-1", mine)
                self.assertNotIn("home-node", mine)
                self.assertIn("home-node", services)
                code, out, _ = await weave("device", "list", state=state, lang="zh-TW")
                mine, _, services = out.partition("主機服務（1）")
                self.assertIn("我的裝置（1）", mine)
                self.assertNotIn("home-node", mine)
                self.assertIn("home-node", services)
            finally:
                for n in nodes:
                    await n.close()
                await prod.stop()
        run(go())

    def test_trial_devices_are_hidden_from_the_list_unless_asked_for(self):
        """A trial device is an app's copy, not one of my devices: `weave device list` leaves it out, `--trial` shows it."""
        import argparse
        import contextlib
        import io
        from unittest import mock
        from cli import mydevices as md
        from cli.main import Report
        base = {"name": "e1", "label": None, "board": EPAPER, "kind": "sim", "added": True, "online": True, "sleepy": False, "asleep": False, "link": "online",
                "last_seen_at": None, "next_wake_at": None, "battery": None, "firmware": None, "caps": [], "apps": [], "removable": False, "why_not": [], "fleet": True}
        listing = {"devices": [dict(base, owner=None), dict(base, name="hello.s3-epaper-1.54g", owner="hello", source="e1")], "removed": [], "now": 0.0, "retention_days": 30}

        async def fake_call(a, method, args=None):
            return listing

        def names(trial):
            a = argparse.Namespace(dev_cmd="list", trial=trial)
            out = io.StringIO()
            with mock.patch.object(md, "call", fake_call), contextlib.redirect_stdout(out):
                asyncio.run(md._run(a, lambda *x, **k: 1, Report, True))
            return [d["name"] for d in json.loads(out.getvalue())["devices"]]
        self.assertEqual(names(False), ["e1"])
        self.assertEqual(names(True), ["e1", "hello.s3-epaper-1.54g"])

    def test_a_missing_hub_is_reported(self):
        async def go():
            code, out, err = await weave("--hub-file", self.tmp + "/none.json", "device", "list", state=self.tmp + "/s")
            self.assertEqual(code, 1)
            self.assertIn("none.json", err)
        run(go())


if __name__ == "__main__":
    unittest.main()
