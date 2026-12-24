"""hub/storage.py: the one way the Hub writes files. Order, only the newest version, whole files after a kill, failures that are seen, and a loop that never waits for the disk."""
import asyncio
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from hub import storage as storage_mod
from hub.storage import Storage, remove_folder, sweep
from tests.support import ROOT


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class Disk:
    """os.fsync of a disk that hangs until `release` (or fails), and what reached it in which order."""

    def __init__(self):
        self.gate, self.reached, self.landed, self.error = threading.Event(), threading.Event(), [], None
        self._replace, self._fsync = os.replace, os.fsync

    def __enter__(self):
        self._p = [mock.patch.object(os, "fsync", self.fsync), mock.patch.object(os, "replace", self.replace)]
        for p in self._p:
            p.start()
        return self

    def __exit__(self, *a):
        self.gate.set()
        for p in self._p:
            p.stop()

    def fsync(self, fd):
        self.reached.set()
        if not self.gate.wait(10):
            raise AssertionError("nobody released the disk")
        if self.error is not None:
            raise self.error
        self._fsync(fd)

    def replace(self, a, b):
        self._replace(a, b)
        self.landed.append((Path(b).name, Path(b).read_text()))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-storage-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.errors = []
        self.st = Storage(on_error=lambda what, e: self.errors.append((what, e)))

    def path(self, name):
        return self.dir / name

    async def hang(self, disk):
        """The thread is inside a sync that does not come back."""
        t = self.st.put(self.path("first"), "x")
        while not disk.reached.is_set():
            await asyncio.sleep(0.005)
        return t

    def test_many_versions_become_one_write_of_the_newest_and_all_waiters_wait_for_it(self):
        async def run():
            with Disk() as disk:
                await self.hang(disk)
                tickets = [self.st.put(self.path("a"), "v%d" % i) for i in range(100)]
                waiters = [asyncio.ensure_future(asyncio.wait_for(t, 20)) for t in (tickets[0], tickets[-1])]
                await asyncio.sleep(0.05)
                self.assertFalse(any(w.done() for w in waiters))
                self.assertEqual(self.st.read_text(self.path("a")), "v99")          # who reads meanwhile gets the newest
                self.assertFalse(self.path("a").exists())
                disk.gate.set()
                await asyncio.gather(*waiters)
                self.assertEqual(disk.landed, [("first", "x"), ("a", "v99")])
        go(run())

    def test_run_names_plain_words_for_the_stop_note(self):
        """storage.run(fn, what=...): the stop note names the words, not the function (no internal word like `withdraw`)."""
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            self.assertTrue(release.wait(10))

        async def run():
            t = self.st.run(slow, what="hub.json")
            while not started.is_set():
                await asyncio.sleep(0.005)
            n, what, _ = self.st.waiting()
            self.assertEqual(what, "hub.json")
            release.set()
            await asyncio.wait_for(t, 10)

        go(run())

    def test_the_order_across_files_is_kept(self):
        """A state that names a picture never reaches the disk before the picture, although an older version of the state was waiting in front of it."""
        async def run():
            with Disk() as disk:
                await self.hang(disk)
                self.st.put(self.path("state"), "old")
                self.st.put(self.path("picture"), "p")
                self.st.run(lambda: disk.landed.append(("moved", "")))
                last = self.st.put(self.path("state"), "names the picture")
                disk.gate.set()
                await last
                self.assertEqual(disk.landed, [("first", "x"), ("picture", "p"), ("moved", ""), ("state", "names the picture")])
        go(run())

    def test_a_file_that_changes_all_the_time_still_reaches_the_disk(self):
        async def run():
            with Disk() as disk:
                disk.gate.set()
                end, seen, n = time.monotonic() + 10, [], 0
                while set(seen) != {"a", "b"} and time.monotonic() < end:                     # how long one write takes is up to the machine; whose turn it is, is not
                    n += 1
                    for name in ("a", "b"):
                        self.st.put(self.path(name), str(n))
                    seen = [name for name, _ in disk.landed]
                    await asyncio.sleep(0)
                self.assertEqual(set(seen), {"a", "b"})
                self.assertLessEqual(max(seen.index("a"), seen.index("b")), 2, seen)           # the thread had taken one of them alone, then both: never later than that
                await self.st.settled()
                self.assertEqual([self.path(x).read_text() for x in "ab"], [str(n)] * 2)
        go(run())

    def test_a_removed_file_stays_away_and_a_later_version_comes_back(self):
        async def run():
            with Disk() as disk:
                await self.hang(disk)
                self.st.put(self.path("a"), "1")
                self.st.remove(self.path("a"))
                self.assertRaises(FileNotFoundError, self.st.read_text, self.path("a"))
                self.st.put(self.path("b"), "1")
                self.st.remove(self.path("b"))
                self.st.put(self.path("b"), "2")
                disk.gate.set()
                await self.st.settled()
                self.assertEqual((self.path("a").exists(), self.path("b").read_text()), (False, "2"))
        go(run())

    def test_pieces_of_a_log_are_in_order_and_go_together(self):
        async def run():
            opened = []
            real = storage_mod._append
            with mock.patch.object(storage_mod, "_append", lambda p, data: (opened.append(p), real(p, data))), Disk() as disk:
                await self.hang(disk)
                for i in range(200):
                    self.st.append(self.path("log"), "%d\n" % i)
                disk.gate.set()
                await self.st.settled()
                self.assertEqual(self.path("log").read_text().split(), [str(i) for i in range(200)])
                self.assertEqual(len(opened), 1)
        go(run())

    def test_a_failure_reaches_the_waiter_and_the_report_and_what_is_kept_is_written_later(self):
        async def run():
            with Disk() as disk:
                disk.gate.set()
                disk.error = OSError(28, "No space left on device")
                self.path("kept").write_text("before")
                kept = self.st.put(self.path("kept"), "v1", keep=True)
                gone = self.st.put(self.path("gone"), "v1")
                for t in (kept, gone):
                    with self.assertRaises(OSError):
                        await t
                await asyncio.sleep(0)
                self.assertEqual([Path(w).name for w, _ in self.errors], ["kept", "gone"])
                self.assertEqual(self.path("kept").read_text(), "before")            # the old version, whole
                self.assertEqual(self.st.read_text(self.path("kept")), "v1")
                self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["kept"])         # and nothing half done beside it
                await self.st.settled()                                              # still full: tried, not reported again
                self.assertEqual(len(self.errors), 2)
                disk.error = None
                await self.st.put(self.path("other"), "o")                           # any later write takes it along
                self.assertEqual(self.path("kept").read_text(), "v1")
                self.assertFalse(self.path("gone").exists())
        go(run())

    def test_a_waiter_that_gives_up_does_not_stop_the_write(self):
        async def run():
            with Disk() as disk:
                await self.hang(disk)
                t = self.st.put(self.path("a"), "1")
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(t, 0.02)
                disk.gate.set()
                await t
                self.assertEqual(self.path("a").read_text(), "1")
        go(run())

    def test_without_a_loop_a_write_is_done_when_the_call_returns_and_raises(self):
        self.st.put(self.path("a"), "1")
        self.assertEqual((self.path("a").read_text(), self.path("a").stat().st_mode & 0o777), ("1", 0o600))
        with mock.patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.st.put(self.path("a"), "2")
        self.assertEqual((self.path("a").read_text(), self.errors), ("1", []))

    def test_a_folder_goes_away_also_when_the_rest_of_an_earlier_one_cannot(self):
        """`.gone-app` is still there with a file that may not be removed: the next folder of that name goes away all the same, and what can be cleared later is cleared."""
        if os.geteuid() == 0:
            self._folder_goes_away_as_nobody()   # root is stopped by no permission: the scenario runs in a child without any privilege
        else:
            self._folder_goes_away(self.dir)

    def _folder_goes_away(self, base):
        for n in ("first", "second", "third"):
            (base / "app" / n).mkdir(parents=True)
            (base / "app" / n / "f").write_text("x")
            if n == "first":
                (base / "app" / n).chmod(0o500)                    # its file cannot be taken out
            remove_folder(base / "app")
            self.assertFalse((base / "app").exists(), n)
        self.assertEqual([p.name for p in base.iterdir()], [".gone-app"])
        (base / ".gone-app" / "first").chmod(0o700)
        sweep([base])
        self.assertEqual(list(base.iterdir()), [])

    def _folder_goes_away_as_nobody(self):
        import pwd
        try:
            nobody = pwd.getpwnam("nobody")
        except KeyError:
            self.skipTest("no nobody user: cannot take the privileges away")
        # Self.dir is 0o700: a child without privileges cannot even walk into
        # it. The scenario runs in a sibling directory that anyone may enter.
        base = Path(tempfile.mkdtemp(prefix="edgeweave-nobody-", dir="/var/tmp"))
        base.chmod(0o777)
        self.addCleanup(shutil.rmtree, base, True)
        pid = os.fork()
        if pid == 0:
            try:
                os.setgid(nobody.pw_gid)
                os.setuid(nobody.pw_uid)
                self._folder_goes_away(base)
            except BaseException:  # noqa: BLE001 - the child reports through its exit code
                import traceback
                traceback.print_exc()
                os._exit(1)
            else:
                os._exit(0)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(status, 0, "the scenario as nobody failed (see the traceback above)")

    def test_work_of_the_thread_cannot_wait_for_the_thread(self):
        with self.assertRaisesRegex(RuntimeError, "waits for the storage thread"):
            self.st.run(lambda: self.st.put(self.path("a"), "1"))

    def test_a_process_that_ends_without_a_word_has_written_everything(self):
        code = ("import asyncio, os, sys, time\nfrom hub.storage import Storage\nreal = os.fsync\nos.fsync = lambda fd: (time.sleep(0.2), real(fd))\nst = Storage()\n"
                "async def main():\n    for i in range(50):\n        st.put(sys.argv[1] + '/a', str(i)); st.append(sys.argv[1] + '/log', '%d ' % i)\nasyncio.run(main())\n")
        subprocess.run([sys.executable, "-c", code, str(self.dir)], cwd=ROOT, check=True, timeout=30)
        self.assertEqual((self.path("a").read_text(), len(self.path("log").read_text().split())), ("49", 50))


KILLED = '''
import asyncio, sys
from hub.deploystate import StateDir, empty_state
async def main():
    s, data, n = StateDir(sys.argv[1]), empty_state(), 0
    data["seq"], data["nodes"] = 0, {"n%d" % i: {"label": "x" * 200, "n": 0} for i in range(400)}
    while True:
        for _ in range(7):
            data["seq"] += 1
            for d in data["nodes"].values():
                d["n"] = data["seq"]
            ticket = s.save(data)
        want = data["seq"]
        await ticket
        print(want, flush=True)
asyncio.run(main())
'''


class KilledTests(unittest.TestCase):
    def test_a_killed_hub_leaves_a_whole_state_that_has_everything_it_said_was_stored(self):
        tmp = tempfile.mkdtemp(prefix="edgeweave-killed-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        rnd = random.Random(506)

        def once(i):
            state = Path(tmp) / str(i)
            p = subprocess.Popen([sys.executable, "-c", KILLED, str(state)], cwd=ROOT, stdout=subprocess.PIPE, text=True)
            try:
                said = int(p.stdout.readline())
                time.sleep(delays[i])
            finally:
                p.send_signal(signal.SIGKILL)
            rest = p.communicate(timeout=20)[0].split("\n")
            said = max([said] + [int(x) for x in rest[:-1] if x])                     # the last piece may be half a line
            data = json.loads((state / "state.json").read_text())
            self.assertGreaterEqual(data["seq"], said)
            self.assertEqual({d["n"] for d in data["nodes"].values()}, {data["seq"]})      # one version, not a mix of two
        delays = [rnd.uniform(0, 0.15) for _ in range(12)]
        for i in range(len(delays)):
            with self.subTest(kill=i):
                once(i)

    def test_killed_in_the_middle_of_a_write_the_old_version_is_whole(self):
        """The worst moment: the new version is written and the disk has not confirmed it."""
        tmp = tempfile.mkdtemp(prefix="edgeweave-killed-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        code = ("import os, sys, time\nfrom hub.storage import Storage\nst = Storage()\nst.put(sys.argv[1] + '/a', 'old')\n"
                "os.fsync = lambda fd: (print('syncing', flush=True), time.sleep(60))\nst.put(sys.argv[1] + '/a', 'new')\n")
        p = subprocess.Popen([sys.executable, "-c", code, tmp], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline(), "syncing\n")
        finally:
            p.kill()
            p.communicate()
        self.assertEqual((Path(tmp) / "a").read_text(), "old")
