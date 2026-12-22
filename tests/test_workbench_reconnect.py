"""The workbench reconnects by itself after the Hub restarts (a real Hub process, restarted for real).

Before the fix the workbench stayed on hub.connected=False until it was rebuilt, and the old connection left
unhandled task exceptions (LinkClosed 'session ended', ConnectionError 'connection ended') behind.
"""
import asyncio
import gc
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from cli import hubfile
from tests.fake_device.node import FakeDevice
from tests.support import ROOT, build
from tests.test_deploy_cli import Prod
from workbench.core import Workbench
from tests.paths import TEST_BOARDS  # noqa: E402

HOST = "waveshare-esp32-s3-epaper-1.54g"


async def until(fn, timeout=25.0, what="condition"):
    end = time.monotonic() + timeout
    while True:
        v = fn()
        if v:
            return v
        if time.monotonic() > end:
            raise AssertionError("timed out waiting for " + what)
        await asyncio.sleep(0.05)


class ReconnectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-reconnect-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = Path(self.tmp) / "state"

    def test_the_workbench_connects_back_after_the_hub_restarts(self):
        async def go():
            loop = asyncio.get_running_loop()
            leaks = []
            loop.set_exception_handler(lambda lp, ctx: leaks.append(ctx.get("message", "") + " " + repr(ctx.get("exception"))))
            prod, wb, nodes = Prod(self.state), None, []
            try:
                await prod.start()
                hub_file = self.state / "hub.json"
                wb = Workbench(prod.info, TEST_BOARDS, "attached")
                wb.reload_info = lambda: hubfile.read(hub_file)          # a restarted Hub has a new token (and maybe port): read the file again
                wb.RECONNECT_MIN, wb.RECONNECT_MAX = 0.1, 0.4             # short waits for the test; production backs off up to 30 s
                await wb.start()
                self.assertTrue(wb.connected)
                self.assertTrue(wb.deploy.enabled)
                old_pid = prod.info["pid"]
                await prod.stop()                                         # the Hub goes away
                await until(lambda: not wb.connected, what="the workbench noticing the Hub is gone")
                self.assertFalse(wb.state_payload()["hub"]["connected"])
                await asyncio.sleep(0.5)                                  # several failed attempts while the Hub is down: still no crash
                self.assertFalse(wb.connected)
                await prod.start()                                        # the Hub comes back: new process, new token
                self.assertNotEqual(prod.info["pid"], old_pid)
                await until(lambda: wb.connected, what="the workbench connecting back")
                await until(lambda: wb.deploy.enabled and wb.has_control, what="the state being fetched again")
                node = FakeDevice(HOST, "epaper", prod.info["token"])        # a device that connects after the restart is seen: the directory is subscribed again
                await node.connect("127.0.0.1", prod.info["port"])
                nodes.append(node)
                await until(lambda: wb.nodes.get("epaper", {}).get("online"), what="the new device in the workbench")
                st = wb.state_payload()
                self.assertTrue(st["hub"]["connected"])
                self.assertIn("epaper", [n["name"] for n in st["nodes"]])
                await until(lambda: any(n["name"] == "epaper" for n in wb.deploy.nodes), what="the Hub's device list fetched again")
            finally:
                for n in nodes:
                    await n.close()
                if wb is not None:
                    await wb.stop()
                await prod.stop()
            gc.collect()
            await asyncio.sleep(0.1)
            gc.collect()
            self.assertEqual(leaks, [], "unhandled task exceptions: %s" % leaks)
        asyncio.run(asyncio.wait_for(go(), 120))


if __name__ == "__main__":
    unittest.main()
