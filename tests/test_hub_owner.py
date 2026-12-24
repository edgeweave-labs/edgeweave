"""The connection file of a Live Hub has one owner (cli/hubowner.py): no other Hub writes it, also not while the Live Hub is starting or stopped, and a file that was changed all the same is put right."""
import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from cli import hubfile, hubowner
from hub.deploystate import StateDir
from hub.stack import Stack
from tests.support import ROOT, build
from tests.support_stop import LiveHub
from workbench import session

LIVE = {"host": "127.0.0.1", "port": 1001, "token": "live", "pid": os.getpid(), "mode": "production"}
OWN = {"host": "127.0.0.1", "port": 1002, "token": "own", "pid": os.getpid(), "mode": "ui"}


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


async def until(fn, timeout=30.0, what="it"):
    end = asyncio.get_running_loop().time() + timeout
    while not fn():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("timed out waiting for " + what)
        await asyncio.sleep(0.02)


class PlaceTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-owner-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.file = self.dir / "hub.json"

    def test_a_live_hub_that_wrote_nothing_yet_and_one_that_is_stopped_have_their_place(self):
        """What the file says is not asked: at a start and after a stop there is none."""
        state = StateDir(self.dir)
        state.lock()
        for what in ("starting", "stopped"):
            with self.subTest(what):
                self.assertEqual(hubowner.claim(OWN, self.file, self.dir / "ui-state", beside=True), self.dir / "hub.json.ui")
                self.assertFalse(self.file.exists())
                with self.assertRaises(hubowner.Taken):
                    hubowner.claim(OWN, self.file)
                with self.assertRaises(hubowner.Taken):
                    hubowner.check(self.file)
            state.unlock()

    def test_a_folder_without_a_live_hub_is_free(self):
        hubowner.check(self.file)
        self.assertEqual(hubowner.claim(OWN, self.file, self.dir / "ui-state", beside=True), self.file)
        self.assertEqual(hubfile.read_raw(self.file), OWN)

    def test_a_hub_that_holds_the_folder_itself_writes_there(self):
        """`weave --hub-file X/hub.json ui --state-dir X`: its own Hub is the one of this folder."""
        StateDir(self.dir).lock()
        self.assertEqual(hubowner.claim(OWN, self.file, self.dir, beside=True), self.file)

    def test_who_looked_before_the_live_hub_came_does_not_write_after_it(self):
        """The Hub of a workbench has seen an empty folder and stands before its write; then a Live Hub starts and writes its file."""
        looked, on, real = threading.Event(), threading.Event(), hubfile.write

        def write(info, path):
            if info is OWN:
                looked.set()
                on.wait(10)
            real(info, path)
        with mock.patch.object(hubfile, "write", write):
            slow = threading.Thread(target=hubowner.claim, args=(OWN, self.file, None, True))
            slow.start()
            self.assertTrue(looked.wait(10))
            StateDir(self.dir).lock()
            live = threading.Thread(target=hubowner.publish, args=(LIVE, self.file))
            live.start()
            live.join(0.3)
            on.set()
            slow.join(10)
            live.join(10)
        self.assertEqual(hubfile.read_raw(self.file), LIVE)

    def test_who_ends_does_not_take_away_what_came_in_between(self):
        looked, on, real = threading.Event(), threading.Event(), hubfile.remove
        hubfile.write(OWN, self.file)

        def remove(path):
            looked.set()
            on.wait(10)
            real(path)
        with mock.patch.object(hubfile, "remove", remove):
            ends = threading.Thread(target=hubowner.withdraw, args=(OWN, self.file))
            ends.start()
            self.assertTrue(looked.wait(10))
            live = threading.Thread(target=hubowner.publish, args=(LIVE, self.file))
            live.start()
            live.join(0.3)
            on.set()
            ends.join(10)
            live.join(10)
        self.assertEqual(hubfile.read_raw(self.file), LIVE)

    def test_many_that_write_at_the_same_time_do_not_get_in_each_others_way(self):
        code = ("import sys\nsys.path.insert(0, %r)\nimport sdk_path\nfrom cli import hubowner\n"
                "for i in range(400): hubowner.publish({'pid': 1, 'port': i, 'token': 'x' * 3000}, sys.argv[1])\n") % str(ROOT)
        ps = [subprocess.Popen([sys.executable, "-c", code, str(self.file)], stderr=subprocess.PIPE, text=True) for _ in range(4)]
        for p in ps:
            self.assertEqual(p.communicate(timeout=60)[1], "")
        self.assertEqual(hubfile.read_raw(self.file)["port"], 399)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["hub.json"])

    def test_a_workbench_that_starts_while_the_live_hub_starts(self):
        """The Live Hub takes its folder while the Hub of the workbench is coming up: when that one is ready, the place is not free any more, although no file is there."""
        real, stop, up = Stack._start, asyncio.Event(), []

        async def start(stack):
            r = await real(stack)
            StateDir(self.dir).lock()
            return r

        async def run():
            with mock.patch.object(Stack, "_start", start):
                t = asyncio.create_task(session.run(hub_file=str(self.file), vibe=False, say=lambda m: None, ready=lambda url, info: up.append(info), stop_event=stop))
                await until(lambda: up or t.done(), what="the workbench")
                self.assertFalse(self.file.exists())
                self.assertEqual(hubfile.read_raw(self.dir / "hub.json.ui")["port"], up[0]["port"])
                stop.set()
                self.assertEqual(await t, 0)
                self.assertFalse((self.dir / "hub.json.ui").exists())
        go(run())


class LiveTests(unittest.TestCase):
    """Real processes."""

    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def test_the_live_hub_puts_its_file_right_and_says_so(self):
        async def run():
            async with LiveHub() as hub:
                await hub.start()
                f = hub.state / "hub.json"
                for what, spoil, word in (("somebody else", lambda: hubfile.write({**OWN, "pid": 4242}, f), "4242"), ("gone", f.unlink, "was gone"), ("not readable", lambda: f.write_text("{"), None)):
                    with self.subTest(what):
                        spoil()
                        await until(lambda: hubfile.read_raw(f) == hub.info, what="the file")
                        if word:
                            await until(lambda: word in hub.output(), what="the journal")
                self.assertEqual(oct(f.stat().st_mode & 0o777), "0o600")
                self.assertEqual((await hub.stop(limit=10))[0], "success")
                await asyncio.sleep(0.2)
                self.assertFalse(f.exists())
        go(run())

    def test_the_workbench_attaches_when_the_live_hub_is_already_up(self):
        """The supported order: the Live Hub first, then the workbench. It attaches; hub.json only ever names the Live Hub."""
        async def run():
            async with LiveHub() as hub:
                f, ui = hub.state / "hub.json", [sys.executable, str(ROOT / "bin" / "weave"), "--hub-file", str(hub.state / "hub.json"), "ui", "--no-vibe"]
                await hub.start()
                p = None
                try:
                    seen = asyncio.ensure_future(self._watch(f))
                    p = await asyncio.create_subprocess_exec(*ui, env=hub.env, stdout=subprocess.DEVNULL)
                    await asyncio.sleep(2.5)
                    seen.cancel()
                    self.assertEqual({(i["pid"], i["mode"]) for i in self.seen[f]}, {(hub.proc.pid, "production")})
                    self.assertIsNone(p.returncode)
                finally:
                    if p is not None and p.returncode is None:
                        p.send_signal(signal.SIGTERM)
                        await asyncio.wait_for(p.wait(), 20)
        self.seen = {}
        go(run())

    def test_the_workbench_started_first_keeps_its_own_hub(self):
        """The other order is user error, not a crash: the workbench keeps its own Hub and never follows the Live Hub.
        Restarting the workbench afterwards attaches it. Nobody removes the Live Hub's file on the way out."""
        async def run():
            async with LiveHub() as hub:
                f, ui = hub.state / "hub.json", [sys.executable, str(ROOT / "bin" / "weave"), "--hub-file", str(hub.state / "hub.json"), "ui", "--no-vibe"]
                p = None
                try:
                    seen = asyncio.ensure_future(self._watch(f))
                    p = await asyncio.create_subprocess_exec(*ui, env=hub.env, stdout=subprocess.DEVNULL)
                    await until(lambda: (hubfile.read_raw(f) or {}).get("mode") == "ui",
                                what="the workbench's own Hub")                        # its own Hub is up before the Live Hub exists
                    await hub.start()
                    await asyncio.sleep(2.5)                                          # long after it would have followed before
                    seen.cancel()
                    self.assertTrue(any(i["mode"] != "production" for i in self.seen[f]))  # it wrote, not just waited
                    self.assertEqual(hubfile.read_raw(f)["mode"], "production")       # in the end the file names the Live Hub
                    self.assertEqual(hubfile.read_raw(f)["pid"], hub.proc.pid)
                    self.assertIsNone(p.returncode)                                   # the workbench is still up, on its own Hub
                    p.send_signal(signal.SIGTERM)
                    await asyncio.wait_for(p.wait(), 20)
                    p = None
                    self.assertEqual(hubfile.read_raw(f)["pid"], hub.proc.pid)        # quitting removes nothing of the Live Hub's
                    p = await asyncio.create_subprocess_exec(*ui, env=hub.env, stdout=subprocess.DEVNULL)
                    await asyncio.sleep(1.5)                                          # restarted, it attaches
                    self.assertEqual(hubfile.read_raw(f)["pid"], hub.proc.pid)
                    self.assertIsNone(p.returncode)
                finally:
                    if p is not None and p.returncode is None:
                        p.send_signal(signal.SIGTERM)
                        await asyncio.wait_for(p.wait(), 20)
        self.seen = {}
        go(run())

    async def _watch(self, f):
        self.seen[f] = []
        while True:
            i = hubfile.read_raw(f)
            if i and i not in self.seen[f]:
                self.seen[f].append(i)
            await asyncio.sleep(0.005)

    def test_a_hub_in_the_foreground_is_told_that_the_place_is_taken(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            state = StateDir(d)
            state.lock()
            state.unlock()
            p = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), "--json", "--hub-file", d + "/hub.json", "hub"], capture_output=True, text=True, timeout=30,
                               env={**os.environ, "EDGEWEAVE_LANG": "en"})
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("belongs to the Live Hub", p.stdout + p.stderr)
            self.assertFalse(os.path.exists(d + "/hub.json"))


if __name__ == "__main__":
    unittest.main()
