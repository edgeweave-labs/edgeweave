"""A stop of the Live Hub takes as long as the disk needs and no longer than it must: nothing that waits for the disk is cut off by a time limit, and nobody who does not end holds it up."""
import asyncio
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from cli import hubfile
from hub import service
from hub.client import Client
from hub.hub import Hub
from hub.stack import Interrupted, Stack
from hub.storage import Storage
from tests.support import ROOT, build
from tests.support_stop import LiveHub
from tests.test_attached_services import REF, unit
from workbench import session

ENDS_IN = 7.0            # a stop that waits for nobody: an app has 4 seconds at the most, a connection 2


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def user_manager():
    """Is there a systemd that runs units for this user?"""
    if not shutil.which("systemd-run"):
        return False
    r = subprocess.run(["systemctl", "--user", "show", "-p", "Version"], capture_output=True, text=True, timeout=10)
    return r.returncode == 0 and "Version=" in r.stdout


class DiskTests(unittest.TestCase):
    """The disk takes much longer than the limit of the stop."""

    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    async def _much_to_write(self, hub):
        """Two apps that change what they keep all the time, a device that gets a name and one that gets a key: four files, three waits for each. Returns the calls, which nobody answers any more."""
        await hub.store_apps("one", "two")
        tool = await hub.tool()
        hub.slow(0.2)
        calls = [asyncio.ensure_future(tool.rpc(tool.hub_id, "devices", m, a, timeout=60)) for m, a in
                 (("rename", {"node": "dev-one", "name": "Kitchen"}), ("pair", {"node": "new-1"}), ("rename", {"node": "dev-two", "name": "Hall"}))]
        await asyncio.sleep(0.6)
        for c in calls:
            c.add_done_callback(lambda f: f.cancelled() or f.exception())
        return calls

    def _all_there(self, hub):
        state = hub.json("state.json")
        self.assertEqual([state["nodes"][n].get("label") for n in ("dev-one", "dev-two")], ["Kitchen", "Hall"])
        self.assertEqual({a: d["state"] for a, d in state["deployments"].items()}, {"one": "active", "two": "active"})       # the stop is no fault of an app
        self.assertEqual(list(hub.json("pairing.json")), ["new-1"])
        self.assertEqual(hub.trace()[-1]["ev"], "hub_stop")
        for app in ("one", "two"):
            self.assertGreater(hub.handed_over(app), 0)
            self.assertGreaterEqual(hub.json("appdata", app + ".json")["n"], hub.handed_over(app))
        self.assertEqual(list(hub.state.rglob("*.tmp")), [])

    def test_a_stop_lasts_as_long_as_the_disk_needs_and_everything_is_there_afterwards(self):
        async def run():
            async with LiveHub() as hub:
                await hub.start()
                await self._much_to_write(hub)
                result, took = await hub.stop(limit=1.0)
                self.assertEqual(result, "success", (took, hub.output()))
                self.assertGreater(took, 1.5)                                     # longer than the limit: the Hub asked for the time
                self.assertRegex(hub.said[0][2], r"STATUS=Stopping: \d+ ")
                self._all_there(hub)
                hub.slow(0)
                await hub.start()                                                 # and the next start finds it
                tool = await hub.tool("cli-again")
                r = await tool.rpc(tool.hub_id, "devices", "list", {}, timeout=20)
                self.assertEqual({d["name"]: d["label"] for d in r["devices"]}, {"dev-one": "Kitchen", "dev-two": "Hall"})
        go(run())

    def test_the_hub_speaks_before_it_waits_for_the_first_time(self):
        """One wait alone is longer than the limit, and nothing had to be written when the signal came."""
        async def run():
            async with LiveHub() as hub:
                await hub.start()
                await asyncio.sleep(0.3)
                hub.slow(1.5)
                result, took = await hub.stop(limit=1.0)
                self.assertEqual((result, took > 1.5), ("success", True), (took, hub.said, hub.output()))
                self.assertFalse((hub.state / "hub.json").exists())
        go(run())

    def test_the_next_hub_keeps_its_connection_file_when_the_old_removal_is_slow(self):
        """舊 Hub 停止時刪連線檔卡在磁碟上,同時起的新 Hub(同資料夾)寫好自己的檔後,
        舊的那一下刪檔不得刪到新檔:資料夾鎖要握到檔刪完之後(先等刪檔、再停 Stack)。"""
        async def run():
            async with LiveHub() as hub:
                await hub.start()
                await asyncio.sleep(0.3)
                hub.slow(1.0)       # 之後每次等磁碟 1 秒:刪連線檔的那一下(unlink)也在裡面
                first = hub.proc
                first.send_signal(signal.SIGTERM)
                disk2 = hub.tmp / "disk2"
                disk2.write_text("0")       # 新 Hub 的磁碟正常
                second = None
                try:
                    # 鎖被舊 Hub 握著時新 Hub 直接退出(資料夾使用中),要等舊的放掉鎖才能起來:
                    # 反覆起一次,直到寫好自己的檔的那一次為止(修前那次會在交棒途中把檔寫好)。
                    end = time.monotonic() + 30
                    while second is None:
                        with open(hub.tmp / "out2", "ab") as out:
                            proc = await asyncio.create_subprocess_exec(
                                *hub.argv, env={**hub.env, "EDGEWEAVE_TEST_DISK": str(disk2)},
                                stdout=out, stderr=out, start_new_session=True)
                        while proc.returncode is None:
                            info = hubfile.read_raw(hub.state / "hub.json")
                            if info and info.get("pid") == proc.pid:
                                second = proc
                                break
                            self.assertLess(time.monotonic(), end, "新 Hub 的檔沒出現:%s" % (hub.tmp / "out2").read_text(errors="replace"))
                            await asyncio.sleep(0.05)
                        if second is None:
                            await proc.wait()
                    # 等舊 Hub 結束,再多等一下:舊的那一下若還會落下,這段時間會落
                    end = time.monotonic() + 30
                    while first.returncode is None:
                        self.assertLess(time.monotonic(), end, hub.output())
                        await asyncio.sleep(0.05)
                    await asyncio.sleep(2)
                    info = hubfile.read_raw(hub.state / "hub.json")
                    self.assertIsNotNone(info, "新 Hub 的 hub.json 被舊 Hub 刪掉了")
                    self.assertEqual(info.get("pid"), second.pid)
                    self.assertIsNone(second.returncode)
                finally:
                    if second is not None:
                        try:
                            os.killpg(second.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        await second.wait()
        go(run())

    def test_signals_that_come_again_change_nothing(self):
        async def run():
            async with LiveHub() as hub:
                await hub.start()
                await self._much_to_write(hub)
                result, took = await hub.stop(limit=1.0, again=0.02)              # until the very end of the process
                self.assertEqual(result, "success", (took, hub.output()))
                self._all_there(hub)
        go(run())

    def test_apps_that_systemd_ends_before_the_hub_gets_a_turn_are_no_faults(self):
        """systemd signals everything that belongs to the unit. On a busy machine the apps are gone when the Hub learns that it is asked to stop."""
        async def run():
            async with LiveHub() as hub:
                await hub.start()
                pids = (await hub.store_apps("one", "two")).values()
                self.assertEqual(len(pids), 2)
                hub.proc.send_signal(signal.SIGSTOP)
                hub.proc.send_signal(signal.SIGTERM)
                for pid in pids:
                    os.kill(pid, signal.SIGTERM)
                await asyncio.sleep(0.3)
                asyncio.get_running_loop().call_later(0.1, hub.proc.send_signal, signal.SIGCONT)
                result, took = await hub.stop(limit=ENDS_IN)
                self.assertEqual(result, "success", (took, hub.output()))
                self.assertEqual({d["state"] for d in hub.json("state.json")["deployments"].values()}, {"active"})
        go(run())

    @unittest.skipUnless(user_manager(), "no systemd that runs units of this user")
    def test_under_systemd_with_the_unit_of_the_documentation(self):
        """The real one, with the [Service] lines of weave-hub.service.example and a limit that is much too short."""
        name = "edgeweave-test-%s" % secrets.token_hex(4)
        ctl = lambda *a: subprocess.run(["systemctl", "--user", *a], capture_output=True, text=True, timeout=60).stdout      # noqa: E731

        async def run():
            async with LiveHub() as hub:
                own = {k: " ".join(v) for (section, k), v in unit(REF / "weave-hub.service.example").items() if section == "Service" and k not in ("WorkingDirectory", "Environment", "ExecStart")}
                props = {**own, "TimeoutStopSec": "1", "LimitCORE": "0", "StandardOutput": "append:%s" % (hub.tmp / "out"), "StandardError": "append:%s" % (hub.tmp / "out")}
                env = {k: hub.env[k] for k in hub.env if k.startswith(("EDGEWEAVE_", "PYTHON"))}
                subprocess.run(["systemd-run", "--user", "--quiet", "--unit", name, "--working-directory", str(ROOT), *("--property=%s=%s" % kv for kv in props.items()),
                                *("--setenv=%s=%s" % kv for kv in env.items()), *hub.argv], check=True, timeout=30)
                try:
                    await hub.up(lambda: "ActiveState=active" in ctl("show", "-p", "ActiveState", name))
                    await self._much_to_write(hub)
                    t0 = time.monotonic()
                    await asyncio.to_thread(ctl, "stop", name)
                    self.assertGreater(time.monotonic() - t0, 1.5)
                    self.assertEqual(ctl("show", "-p", "Result", name).strip(), "Result=success", hub.output())
                    self.assertNotIn("NotifyAccess", hub.output())                  # nothing to complain about in this unit
                    self._all_there(hub)
                finally:
                    ctl("kill", "-s", "KILL", name)
                    ctl("reset-failed", name)
        go(run())


# `weave hub --production` whose token the test knows, and in which the app "two" takes long to be made ready: devices come back while the Hub is still starting, the app "one" runs already.
SLOW_START = '''
import secrets, sys, time
sys.path.insert(0, %r)
import sdk_path
secrets.token_hex = lambda n=16: "known" * 4
from hub import deploysrc
real = deploysrc.extract
def extract(repo, sha, dest):
    if "/two/" in str(dest):
        time.sleep(600)
    return real(repo, sha, dest)
deploysrc.extract = extract
from cli.main import main
sys.exit(main(sys.argv[1:]))
''' % str(ROOT)


class StartingHub(LiveHub):
    slow_start = False

    @property
    def argv(self):
        return [sys.executable, "-c", SLOW_START, *super().argv[2:]] if self.slow_start else super().argv

    async def start_slowly(self, port):
        """Returns when "one" runs and "two" is being made ready."""
        self.slow_start = True
        with open(self.tmp / "out", "ab") as out:
            self.proc = await asyncio.create_subprocess_exec(*self.argv, "--port", str(port), env={**self.env, "NOTIFY_SOCKET": str(self.tmp / "notify")}, stdout=out, stderr=out, start_new_session=True)
        self.slow_start = False
        self.info = {"host": "127.0.0.1", "port": port, "token": "known" * 4}
        device, end = None, time.monotonic() + 30
        while True:
            try:
                device = device or await self.device("dev-one")
                pids = [e["pid"] for e in self.trace() if e["ev"] == "app_start"]
                resumed = [e["app"] for e in self.trace() if e["ev"] == "deploy_resume"]
                if pids and "two" in resumed:
                    return pids
            except (OSError, ValueError):
                pass
            assert time.monotonic() < end and self.proc.returncode is None, self.output()
            await asyncio.sleep(0.05)


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


class StopDuringStartTests(unittest.TestCase):
    """The signal comes before the Hub is up (an update that is taken back at once, a computer that shuts down again)."""

    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def test_it_ends_at_once_and_no_app_is_faulted(self):
        async def run():
            async with StartingHub() as hub:
                await hub.start()
                await hub.store_apps("one", "two")
                self.assertEqual((await hub.stop(limit=ENDS_IN))[0], "success")
                pids = await hub.start_slowly(free_port())
                self.assertFalse((hub.state / "hub.json").exists())                 # it is not up
                asyncio.get_running_loop().call_soon(lambda: [os.kill(p, signal.SIGTERM) for p in pids])        # systemd signals the Hub and everything that belongs to it
                result, took = await hub.stop(limit=ENDS_IN)
                self.assertEqual(result, "success", (took, hub.output()))
                self.assertNotIn("Traceback", hub.output())
                self.assertFalse((hub.state / "hub.json").exists())
                self.assertEqual({a: d["state"] for a, d in hub.json("state.json")["deployments"].items()}, {"one": "active", "two": "active"})
                await hub.start()                                                    # and both come back
                for n in ("one", "two"):
                    await hub.device("dev-" + n)
                end = time.monotonic() + 20
                while {e["app"] for e in hub.trace() if e["ev"] == "app_start"} != {"one", "two"}:
                    self.assertLess(time.monotonic(), end, hub.output())
                    await asyncio.sleep(0.05)
        go(run())

    def test_what_a_start_had_begun_is_ended(self):
        """Also in a program that goes on (a workbench): the folder is free again, and the next start is a whole one."""
        async def run():
            with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                stop, there = asyncio.Event(), asyncio.Event()

                async def forever(deployer):
                    there.set()
                    await asyncio.Event().wait()
                stack = Stack(d, sources=[], stop=stop)
                with mock.patch("hub.deploy.Deployer.start", forever):
                    starting = asyncio.ensure_future(stack.start())
                    await there.wait()
                    stop.set()
                    with self.assertRaises(Interrupted):
                        await asyncio.wait_for(starting, ENDS_IN)
                with self.assertRaises(OSError):
                    await asyncio.open_connection("127.0.0.1", stack.hub.port)
                await (await Stack(d, sources=[]).start()).stop()
        go(run())

    def test_a_workbench_that_is_told_to_end_while_its_own_hub_starts(self):
        """stop_event 在自建 Hub 還沒起來時就 set：公開版不會立刻停，而是把啟動跑完才結束；
        結束時 rc 0，不留連線檔。"""
        async def run():
            with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                from hub import deploy as hub_deploy
                stop = asyncio.Event()
                real_start = hub_deploy.Deployer.start

                async def slow(deployer):
                    await asyncio.sleep(2)        # 啟動慢，但會完成
                    await real_start(deployer)
                with mock.patch("hub.deploy.Deployer.start", slow):
                    t = asyncio.ensure_future(session.run(hub_file=d + "/hub.json", vibe=False, say=lambda m: None, stop_event=stop))
                    await asyncio.sleep(0.5)      # 啟動中
                    stop.set()
                    self.assertEqual(await asyncio.wait_for(t, ENDS_IN), 0)   # 跑完啟動才結束
                self.assertFalse(os.path.exists(d + "/hub.json"))
        go(run())


class NobodyHoldsItUpTests(unittest.TestCase):
    """The disk is quick; somebody does not end."""

    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def test_apps_that_do_not_end_are_ended_together(self):
        async def run():
            async with LiveHub() as hub:
                await hub.start()
                for pid in (await hub.store_apps("one", "two", "three")).values():
                    os.kill(pid, signal.SIGSTOP)                                  # hears neither "quit" nor SIGTERM
                result, took = await hub.stop(limit=ENDS_IN)
                self.assertEqual(result, "success", took)
                self.assertEqual({d["state"] for d in hub.json("state.json")["deployments"].values()}, {"active"})
        go(run())

    def test_a_thread_that_waits_for_an_answer_from_outside_does_not_hold_the_end(self):
        async def run():
            silent = socket.create_server(("127.0.0.1", 0))                       # takes connections and never answers
            try:
                async with LiveHub() as hub:
                    await hub.start()
                    tool = await hub.tool()
                    call = asyncio.ensure_future(tool.rpc(tool.hub_id, "launcher", "list", {"launcher": "http://127.0.0.1:%d" % silent.getsockname()[1]}, timeout=30))
                    call.add_done_callback(lambda f: f.cancelled() or f.exception())
                    conn, _ = await asyncio.to_thread(silent.accept)
                    result, took = await hub.stop(limit=ENDS_IN)
                    conn.close()
                    self.assertEqual(result, "success", took)
            finally:
                silent.close()
        go(run())

    def test_a_connection_that_takes_nothing_any_more_is_cut(self):
        """A device that fell asleep in the middle of a picture: TCP goes on trying for a quarter of an hour."""
        async def run():
            hub = Hub("t")
            await hub.start()
            reader, writer = await self._small_window(hub.port)
            c = Client("cli-deaf", "cli", [], "t")
            with mock.patch.object(asyncio, "open_connection", mock.AsyncMock(return_value=(reader, writer))):
                await c.connect("127.0.0.1", hub.port)
            c._reader.cancel()
            writer.transport.pause_reading()
            rec = next(r for r in hub.registry.values() if r.name == "cli-deaf")
            for _ in range(40):
                rec.ep.send_deliver(1, hub.hub_id, hub.T["manifest"], b"\0" * 500_000)
            await asyncio.sleep(0.5)
            t0 = time.monotonic()
            await asyncio.wait_for(hub.stop(), ENDS_IN)
            self.assertLess(time.monotonic() - t0, ENDS_IN)
            writer.transport.abort()
        go(run())

    async def _small_window(self, port):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.setblocking(False)
        await asyncio.get_running_loop().sock_connect(s, ("127.0.0.1", port))
        return await asyncio.open_connection(sock=s)


# `weave ui` without a Live Hub has a Hub of its own. argv: a folder and a signal. The signal
# comes once the workbench is up (the public session only handles signals from then on).
OWN_HUB = '''
import asyncio, os, signal, sys
from workbench import session
def ready(url, info):
    asyncio.get_running_loop().call_later(2.0, lambda: os.kill(os.getpid(), getattr(signal, sys.argv[2])))
sys.exit(asyncio.run(session.run(hub_file=sys.argv[1] + "/hub.json", vibe=False, say=lambda m: None, ready=ready)))
'''


class WorkbenchTests(unittest.TestCase):
    def test_a_signal_after_the_workbench_is_up_ends_it_cleanly(self):
        """公開版只在起來之後才接訊號：起來之後來的訊號（Ctrl-C 或停服務）乾淨收尾，
        不留連線檔。起來之前來的訊號和收尾中再來的訊號，照公開版會直接打掉行程。"""
        for sig in ("SIGINT", "SIGTERM"):
            for ignored in (False, True):                      # a program that a script starts in the background has SIGINT ignored until it asks for it
                with self.subTest(sig, ignored=ignored), tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                    p = subprocess.run([sys.executable, "-c", OWN_HUB, d, sig], cwd=ROOT, capture_output=True, text=True, timeout=60,
                                       preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN if ignored else signal.default_int_handler))
                    self.assertEqual(p.returncode, 0, p.stderr[-600:])
                    self.assertFalse((Path(d) / "hub.json").exists())


class SayingSoTests(unittest.TestCase):
    """What the service manager hears (hub/service.py)."""

    def setUp(self):
        d = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.sock.close)
        self.sock.bind(str(self.dir / "notify"))
        self.sock.setblocking(False)
        p = mock.patch.dict(os.environ, {"NOTIFY_SOCKET": str(self.dir / "notify")})
        p.start()
        self.addCleanup(p.stop)

    def heard(self):
        out = []
        while True:
            try:
                out.append(self.sock.recv(4096).decode())
            except BlockingIOError:
                return out

    def test_only_what_waits_for_the_disk_asks_for_time(self):
        """A stop that hangs for another reason is silent, so that the normal limit ends it."""
        st, free = Storage(), threading.Event()
        self.addCleanup(free.set)
        with service.still_writing(lambda: service.in_words([st.waiting()]), every=0.02, more=7):
            time.sleep(0.2)
            self.assertEqual(self.heard(), [])
            threading.Thread(target=st.run, args=(free.wait,), daemon=True).start()
            time.sleep(0.2)
            said = self.heard()
            self.assertGreater(len(said), 3)
            self.assertEqual(said[0].split("\n")[0], "EXTEND_TIMEOUT_USEC=7000000")
            free.set()
            time.sleep(0.2)
            self.heard()
            time.sleep(0.2)
            self.assertEqual(self.heard(), [])

    def test_it_speaks_while_the_event_loop_stands_still(self):
        with service.still_writing(lambda: "1 to write", every=0.02):
            time.sleep(0.2)                                                       # nobody gives the loop a turn: there is none
        self.assertGreater(len(self.heard()), 3)

    def test_a_unit_that_does_not_listen_is_noticed(self):
        me, other = str(os.getpid()), "1"
        for pid, address, deaf in ((me, "", True), (me, "/x", False), (other, "", False), ("", "", False)):       # other: a shell that some service started
            with mock.patch.dict(os.environ, {"SYSTEMD_EXEC_PID": pid, "NOTIFY_SOCKET": address}):
                self.assertEqual(service.nobody_listens(), deaf, (pid, address))

    def test_a_manager_that_is_gone_and_no_manager_are_no_error(self):
        os.unlink(self.dir / "notify")
        with service.still_writing(lambda: "1 to write", every=0.02):
            time.sleep(0.1)
        with mock.patch.dict(os.environ):
            del os.environ["NOTIFY_SOCKET"]
            with service.still_writing(self.fail):
                pass

    def test_files_are_finished_when_another_part_of_the_stop_fails(self):
        """A plugin's devices or an app that raises: the rest of the stop is still done, and the reason is not lost."""
        async def run():
            stack = await Stack(self.dir / "state", sources=[]).start()
            stack.state.storage.put(self.dir / "state" / "x", "whole")
            with mock.patch.object(stack.deployer.tryout, "stop_apps", side_effect=RuntimeError("a plugin")):
                with self.assertRaisesRegex(RuntimeError, "a plugin"):
                    await stack.stop()
            self.assertEqual((self.dir / "state" / "x").read_text(), "whole")
            self.assertIsNone(stack.unwritten())
            await (await Stack(self.dir / "state", sources=[]).start()).stop()       # the folder is free again
        go(run())


class TerminalNoteTests(unittest.TestCase):
    """Ctrl-C while the stop waits for the disk: one line on the terminal, silence otherwise."""

    def _terminal(self, unwritten, hold=0.2, grace=0.01):
        from hub import service as hub_service
        said = []
        with mock.patch.object(sys.stderr, "isatty", return_value=True), \
                mock.patch("builtins.print", lambda *a, **k: said.append(" ".join(str(x) for x in a))):
            with hub_service.still_writing(unwritten, terminal_grace=grace):
                time.sleep(hold)
        return said

    def test_a_stop_that_waits_says_so_on_a_terminal(self):
        said = self._terminal(lambda: "2 to write, state.json for 3 s")
        self.assertEqual(len(said), 1, said)
        self.assertIn("2 to write", said[0])

    def test_a_stop_that_waits_for_nothing_stays_silent(self):
        self.assertEqual(self._terminal(lambda: None), [])

    def test_a_stop_that_ends_inside_the_grace_stays_silent(self):
        self.assertEqual(self._terminal(lambda: "1 to write", hold=0, grace=30), [])

    def test_the_note_speaks_the_caller_language(self):
        """The note thread carries the caller's language: under zh-TW the line is Chinese, not English."""
        from hub import msg as hub_msg
        with hub_msg.using("zh-TW"):
            said = self._terminal(lambda: "2 to write, hub.json for 3 s")
        self.assertEqual(len(said), 1, said)
        self.assertIn("收尾", said[0])
        self.assertNotIn("Still stopping", said[0])


if __name__ == "__main__":
    unittest.main()
