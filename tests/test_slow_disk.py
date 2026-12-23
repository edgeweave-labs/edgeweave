"""A disk that does not answer for ten seconds must not stop the Hub (hub/storage.py): devices come and go, tools get answers, heartbeats arrive. Who was promised "it is stored" waits, alone."""
import asyncio
import json
import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from hostnode.photoinbox import PhotoInbox
from hub.apphost import AppHost
from hub.client import RpcError
from tests.support_deploy import EPAPER, MONO
from tests.test_apphost import TOML_SCREEN, make_app
from tests.test_hub_devices import DevEnv

DISK = 10.0          # seconds that one fsync takes
PROMPT = 2.0         # what counts as at once, on a machine that is busy with other things


class SlowDisk:
    """Every os.fsync takes DISK seconds, or until the test has seen enough (`release`)."""

    def __init__(self):
        self.free, self.error, self.syncs = threading.Event(), None, 0
        self._real = os.fsync

    def __enter__(self):
        self._p = mock.patch.object(os, "fsync", self._fsync)
        self._p.start()
        return self

    def __exit__(self, *a):
        self.free.set()
        self._p.stop()

    def _fsync(self, fd):
        self.syncs += 1
        self.free.wait(DISK)
        if self.error is not None:
            raise self.error
        self._real(fd)

    def release(self):
        self.free.set()


class Beat:
    """The longest time that the event loop gave nobody a turn."""

    async def __aenter__(self):
        self.worst = 0.0
        self._t = asyncio.ensure_future(self._run())
        await asyncio.sleep(0)
        return self

    async def __aexit__(self, *a):
        await asyncio.sleep(0)
        self._t.cancel()

    async def _run(self):
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.02)
            now = time.monotonic()
            self.worst, last = max(self.worst, now - last), now


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


class SlowDiskTests(unittest.TestCase):
    def state(self, env):
        return json.loads((env.state_path / "state.json").read_text())

    def test_devices_and_tools_are_served_while_the_state_is_on_its_way_to_the_disk(self):
        async def run():
            async with DevEnv() as env:
                await env.add_node("a", EPAPER)
                with SlowDisk() as disk:
                    async with Beat() as beat:
                        t = time.monotonic()
                        for name in ("b", "c"):                                   # each arrival saves the state
                            await env.add_node(name, MONO)
                        self.assertTrue(await env.shot("a"))                      # a device answers a tool
                        self.assertEqual({d["name"] for d in (await env.listing())["devices"]}, {"a", "b", "c"})        # and so does the Hub
                        took = time.monotonic() - t
                    self.assertGreater(disk.syncs, 0)
                    self.assertFalse(disk.free.is_set())
                    self.assertLess(beat.worst, PROMPT)
                    self.assertLess(took, DISK)
                    disk.release()
                    await env.hub.storage.settled()
                self.assertEqual(set(self.state(env)["nodes"]), {"a", "b", "c"})
        go(run())

    def test_a_change_is_answered_when_it_is_stored_and_nobody_else_waits(self):
        async def run():
            async with DevEnv() as env:
                await env.add_node("a", EPAPER)
                await env.hub.storage.settled()
                with SlowDisk() as disk:
                    async with Beat() as beat:
                        change = asyncio.ensure_future(env.dev("rename", node="a", name="Kitchen"))
                        pair = asyncio.ensure_future(env.dev("pair", node="new-1"))
                        again = asyncio.ensure_future(env.dev("pair", node="new-1"))
                        await asyncio.sleep(0.3)
                        self.assertEqual((await env.device("a"))["label"], "Kitchen")
                        self.assertFalse(change.done() or pair.done())
                        self.assertNotEqual(self.state(env)["nodes"]["a"].get("label"), "Kitchen")
                        self.assertNotIn("new-1", env.hub.keys.by_name)           # a key counts when it is stored
                    self.assertLess(beat.worst, PROMPT)
                    disk.release()
                    self.assertTrue((await change)["ok"])
                    self.assertEqual(self.state(env)["nodes"]["a"]["label"], "Kitchen")
                    key = (await pair)["key"]
                    self.assertEqual((await again)["code"], "name_taken")         # not a second key over the first
                self.assertEqual(json.loads((env.state_path / "pairing.json").read_text()), {"new-1": key})
        go(run())

    def test_the_answer_of_an_install_names_a_picture_that_is_stored(self):
        """The picture is read back by another task than the one that answers: the answer waits for that too."""
        from cli import imaging
        real = imaging.png_bytes

        def slow(*args):
            time.sleep(1.0)
            return real(*args)

        async def run():
            async with DevEnv() as env:
                env.repo.show_app("a", "one")
                await env.add_node("e1")
                with mock.patch.object(imaging, "png_bytes", slow):
                    r = await env.deploy("a", ["e1"])
                    png = env.state_path / r["deployment"]["targets"][0]["evidence"]["png"]
                    self.assertTrue(png.exists(), r)
                    self.assertIn("e1", self.state(env)["deployments"]["a"]["evidence"])
        go(run())

    def test_a_change_that_cannot_be_stored_is_not_called_done_and_the_next_write_brings_it(self):
        async def run():
            async with DevEnv() as env:
                await env.add_node("a", EPAPER)
                await env.hub.storage.settled()
                with SlowDisk() as disk:
                    disk.release()
                    disk.error = OSError(28, "No space left on device")
                    with self.assertRaisesRegex(RpcError, "No space left"):
                        await env.dev("rename", node="a", name="Kitchen")
                    with self.assertRaisesRegex(RpcError, "No space left.*nothing was changed"):       # the reason, in words for the person who asked
                        await env.dev("pair", node="new-1")
                    self.assertNotIn("new-1", env.hub.keys.by_name)
                    seen = {Path(e["file"]).name for e in env.events("storage_error")}
                    self.assertEqual(seen, {"state.json", "pairing.json"})
                    self.assertTrue((await env.listing())["devices"])             # the Hub goes on
                    disk.error = None
                    self.assertTrue((await env.dev("pair", node="new-2"))["ok"])
                self.assertEqual(self.state(env)["nodes"]["a"]["label"], "Kitchen")
                self.assertEqual(set(json.loads((env.state_path / "pairing.json").read_text())), {"new-2"})
        go(run())

    def test_the_settings_of_an_app_do_not_stop_the_hub_and_the_next_start_reads_the_newest(self):
        lua = 'local weave = require "weave"\nfor i = 1, 30 do weave.store.set("n", i) end\nweave.log("n=" .. tostring(weave.store.get("n")))\n'
        again = 'local weave = require "weave"\nweave.log("again=" .. tostring(weave.store.get("n")))\n'

        async def run():
            async with DevEnv() as env:
                await env.add_node("a", EPAPER)
                await env.hub.storage.settled()
                store = Path(env.tmp) / "appdata"
                with SlowDisk() as disk:
                    async with Beat() as beat:
                        first = AppHost(env.hub, make_app(env.tmp, TOML_SCREEN, lua, name="s1"), store_dir=store)
                        await first.start()
                        await env.wait_for(lambda: env.events("app_log", msg="n=30"))
                        await env.wait_for(lambda: first.store.get("n") == 30)
                        await first.stop()
                        second = AppHost(env.hub, make_app(env.tmp, TOML_SCREEN, again, name="s2"), store_dir=store)
                        await second.start()
                        await env.wait_for(lambda: env.events("app_log", msg="again=30"))
                        await second.stop()
                    self.assertLess(beat.worst, PROMPT)
                    self.assertLessEqual(disk.syncs, 2)                           # thirty changes are not thirty writes
                    disk.release()
                    await env.hub.storage.settled()
                self.assertEqual(json.loads(first.store_path.read_text()), {"n": 30})
        go(run())

    def test_a_hub_that_stops_has_written_the_newest_state(self):
        async def run():
            async with DevEnv() as env:
                await env.add_node("a", EPAPER)
                with SlowDisk() as disk:
                    await env.add_node("b", MONO)
                    env.deployer.data["nodes"]["b"]["label"] = "Hall"
                    env.deployer.save()
                    asyncio.get_running_loop().call_later(0.3, disk.release)
                    await env.restart()
                    self.assertEqual(env.deployer.data["nodes"]["b"]["label"], "Hall")
        go(run())

    def test_the_records_of_a_device_move_in_the_order_of_what_happened(self):
        """Removing and restoring a device moves its folder while a line for it is still on its way."""
        async def run():
            async with DevEnv() as env:
                from hub import opslog
                from hub.nodehealth import node_dir
                ops = opslog.OpsLog(env.hub, env.state_path)
                n = await env.add_node("a", EPAPER)
                await env.dev("rename", node="a", name="Hall")
                await n.close()
                await env.settle()
                self.assertTrue((await env.dev("remove", node="a"))["ok"])
                self.assertEqual(ops.last("a")["method"], "remove")               # known before the line is in the file
                self.assertTrue((await env.dev("restore", node="a"))["ok"])
                await env.hub.storage.settled()
                self.assertTrue(node_dir(env.state_path, "a").is_dir())
                self.assertEqual([e["method"] for e in opslog.read(env.state_path, "a")], ["rename", "remove", "restore"])
        go(run())

    def test_a_picture_for_the_inbox_is_acknowledged_when_it_is_stored_and_stops_nobody(self):
        jpeg = b"\xff\xd8\xff" + b"x" * 1000 + b"\xff\xd9"

        async def run():
            async with DevEnv() as env:
                box = PhotoInbox(Path(env.tmp) / "inbox")
                with SlowDisk() as disk:
                    async with Beat() as beat:
                        got = asyncio.ensure_future(box.receive(jpeg, "image/jpeg"))
                        await asyncio.sleep(0.3)
                        self.assertFalse(got.done())
                    self.assertLess(beat.worst, PROMPT)
                    disk.release()
                    r = await got
                self.assertEqual((r["ok"], (box.folder / r["name"]).read_bytes()), (True, jpeg))
        go(run())


class EveryWriterTests(unittest.TestCase):
    def test_nothing_else_in_the_hub_waits_for_the_disk(self):
        """The Hub and the host node replace and sync files in one place. A new `os.fsync` or `os.replace` elsewhere is a write that can stop the event loop."""
        root = Path(__file__).resolve().parent.parent
        found = [(p.relative_to(root).as_posix(), i) for d in ("hub", "hostnode") for p in sorted((root / d).glob("*.py")) for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                 if any(w in line.split("#")[0] for w in ("os.fsync(", "os.replace(", ".write_text(", ".write_bytes("))]
        allowed = {"hub/storage.py", "hostnode/photoinbox.py",                               # the inbox files a picture in the thread of its Storage
                   "hostnode/photoweb_source.py",                                            # the photo source works in a thread
                   "hub/apppack.py", "hub/crashdecode.py", "hub/molt_release.py"}            # `weave device ota publish` and `weave app pack`: the command line, not the Hub
        self.assertEqual([f for f in found if f[0] not in allowed], [])
