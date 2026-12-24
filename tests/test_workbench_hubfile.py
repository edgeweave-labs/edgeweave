"""hubfile 所有權：工作台自建的 Hub 不得覆寫或清掉正式（production）Hub 的連線檔。

改接：工作台啟動時連上自建 Hub，之後正式 Hub 就緒（同一個連線檔變成活的正式宣告）
就收掉自建 Hub 改接過去；先後的任何組合都收斂到「接上活著的正式 Hub」或「自己獨立跑」。
退場時只清掉自己寫的檔。

重現的線上事故（2026-12-12 開機競速）：三個 unit 同秒啟動時，工作台讀到過期正式檔後
自起 Hub 並覆寫同路徑，正式提供者跟著連錯 Hub，生產目錄永遠缺提供者。修法：正式檔被
正式宣告佔著（死活都不論）時自建 Hub 寫到旁邊的自用檔，永遠不覆寫、不刪除正式檔。
"""
import asyncio
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cli import hubfile
from hub.hub import Hub
from hub.trace import Trace
from tests.support import ROOT
from workbench import session

DEAD_PID = 99999999            # 必不存在的 pid：讓 hubfile.read 走 stale 分支


async def until(fn, timeout=15.0, what="condition"):
    import time
    end = time.monotonic() + timeout
    while True:
        v = fn()
        if v:
            return v
        if time.monotonic() > end:
            raise AssertionError("timed out waiting for " + what)
        await asyncio.sleep(0.05)


class HubfileOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-hubfile-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.hub_file = self.tmp / "hub.json"

    def _run_session(self, infos, hub_file=None, **kw):
        stop = asyncio.Event()
        task = asyncio.create_task(session.run(
            host="127.0.0.1", port=0, hub_file=str(hub_file or self.hub_file), vibe=False, say=lambda *a: None,
            ready=lambda url, info: infos.append(dict(info)), stop_event=stop, **kw))
        return task, stop

    async def _port_open(self, port):
        try:
            _r, w = await asyncio.open_connection("127.0.0.1", port)
            w.close()
            return True
        except OSError:
            return False

    def test_own_hub_never_overwrites_or_removes_a_stale_production_hubfile(self):
        async def go():
            stale = {"host": "127.0.0.1", "port": 1, "token": "stale-token", "pid": DEAD_PID,
                     "mode": "production", "state_dir": "/nonexistent/state"}
            self.hub_file.write_text(json.dumps(stale), encoding="utf-8")
            before = self.hub_file.read_bytes()
            infos = []
            task, stop = self._run_session(infos)
            try:
                await until(lambda: infos, what="own hub ready")
                self.assertNotEqual(infos[-1]["port"], 1)              # 自建 Hub 用自己的埠
                self.assertEqual(self.hub_file.read_bytes(), before)   # 正式檔沒被覆寫
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
            self.assertEqual(self.hub_file.read_bytes(), before)       # 退場也不清掉正式檔
            self.assertFalse(await self._port_open(infos[-1]["port"]))  # 自建 Hub 已收掉
        asyncio.run(asyncio.wait_for(go(), 60))

    def test_a_production_hub_that_appears_later_is_followed(self):
        """之後才起來的正式 Hub，工作台收掉自建 Hub 改接過去：結束時接的是正式 Hub，
        正式 Hub 還在、連線檔是它的（自建 Hub 的退場不清掉別人的檔）。"""
        async def go():
            infos = []
            task, stop = self._run_session(infos)
            hub = trace = None
            try:
                await until(lambda: infos, what="own hub ready")
                own_port = infos[-1]["port"]
                token = secrets.token_hex(16)
                trace = Trace(str(self.tmp / "prod-trace.jsonl"))
                hub = Hub(token, trace=trace)
                await hub.start()
                prod_info = {"host": "127.0.0.1", "port": hub.port, "token": token,
                             "pid": os.getpid(), "mode": "production", "state_dir": str(self.tmp)}
                hubfile.write(prod_info, str(self.hub_file))           # 正式 Hub 就緒：寫入同一個正式檔
                await until(lambda: len(infos) >= 2, what="adopted ready")   # 第二代：接上正式 Hub
                self.assertEqual(infos[-1]["port"], hub.port)          # 接上的就是正式 Hub
                self.assertFalse(await self._port_open(own_port))      # 自建 Hub 已收掉
                self.assertTrue(await self._port_open(hub.port))       # 正式 Hub 還活著
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
                if hub is not None:
                    await hub.stop()
                if trace is not None:
                    trace.close()
            self.assertEqual(json.loads(self.hub_file.read_text(encoding="utf-8"))["port"], prod_info["port"])
        asyncio.run(asyncio.wait_for(go(), 60))

    def test_a_running_production_hub_is_attached_at_startup(self):
        """先開正式 Hub 再開工作台：直接接上，不自建第二個 Hub。"""
        async def go():
            token = secrets.token_hex(16)
            trace = Trace(str(self.tmp / "prod-trace.jsonl"))
            hub = Hub(token, trace=trace)
            await hub.start()
            try:
                hubfile.write({"host": "127.0.0.1", "port": hub.port, "token": token,
                               "pid": os.getpid(), "mode": "production",
                               "state_dir": str(self.tmp)}, str(self.hub_file))
                infos = []
                task, stop = self._run_session(infos)
                try:
                    await until(lambda: infos, what="attached ready")
                    self.assertEqual(infos[-1]["port"], hub.port)      # 接上的就是正式 Hub
                    self.assertFalse((self.tmp / "ui-state").exists())  # 沒自建狀態
                finally:
                    stop.set()
                    await asyncio.wait_for(task, 20)
            finally:
                await hub.stop()
                trace.close()
        asyncio.run(asyncio.wait_for(go(), 60))

    def test_a_provider_reading_the_production_hubfile_binds_to_the_production_hub(self):
        """正式提供者（host-services 的 photo.library）照正式 unit 的做法讀 hubfile 連入：
        它必須落在正式 Hub 的目錄裏、且綁得到 photo.library——不是連到別的 Hub 實例。"""
        async def go():
            from tests.fake_device.node import FakeDevice
            token = secrets.token_hex(16)
            trace = Trace(str(self.tmp / "prod-trace.jsonl"))
            hub = Hub(token, trace=trace)
            await hub.start()
            node = None
            try:
                prod_info = {"host": "127.0.0.1", "port": hub.port, "token": token,
                             "pid": os.getpid(), "mode": "production", "state_dir": str(self.tmp)}
                hubfile.write(prod_info, str(self.hub_file))
                info = hubfile.read(str(self.hub_file))                # 提供者程序就是這樣讀的
                node = FakeDevice("host-services", "host", info["token"])
                await node.connect(info["host"], info["port"])
                await until(lambda: "host" in {n["name"] for n in hub.directory.snapshot()["nodes"]},
                            what="provider manifesting on the production Hub")
                host_node = next(n for n in hub.directory.snapshot()["nodes"] if n["name"] == "host")
                kinds = {c["kind"] for c in host_node["caps"]}
                self.assertIn("photo.library", kinds)
            finally:
                if node is not None:
                    await node.close()
                await hub.stop()
                trace.close()
        asyncio.run(asyncio.wait_for(go(), 60))

    def test_hubfile_ownership_helpers(self):
        p = str(self.hub_file)
        self.assertIsNone(hubfile.read_raw(p))
        self.assertFalse(hubfile.remove_if(p, os.getpid(), 1234))
        hubfile.write({"host": "127.0.0.1", "port": 4321, "token": "t", "pid": os.getpid(), "mode": "production"}, p)
        info = hubfile.read_raw(p)
        self.assertTrue(hubfile.is_production(info))
        self.assertTrue(hubfile.alive(info))
        self.assertFalse(hubfile.alive({"pid": DEAD_PID}))
        self.assertFalse(hubfile.remove_if(p, os.getpid(), 9999))      # 埠不對：不是我的檔
        self.assertTrue(self.hub_file.exists())
        self.assertTrue(hubfile.remove_if(p, os.getpid(), 4321))       # pid＋埠都對：才清
        self.assertFalse(self.hub_file.exists())

    def test_standalone_own_hub_still_writes_and_cleans_its_own_file(self):
        async def go():
            infos = []
            task, stop = self._run_session(infos)
            try:
                await until(lambda: infos, what="own hub ready")
                self.assertTrue(self.hub_file.exists())                # 獨立模式：自己的檔照寫
                self.assertEqual(json.loads(self.hub_file.read_text(encoding="utf-8"))["port"], infos[-1]["port"])
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
            self.assertFalse(self.hub_file.exists())                   # 還是自己的檔時，退場照清
        asyncio.run(asyncio.wait_for(go(), 60))


    def test_state_dir_pointing_at_the_live_folder_is_refused(self):
        """--state-dir 指到正式 Hub 的資料夾：直接拒絕並說明，不默默換地方。"""
        from hub.deploystate import default_state_dir
        live = default_state_dir()
        said = []
        rc = asyncio.run(session.run(
            host="127.0.0.1", port=0, hub_file=str(self.tmp / "other.json"), vibe=False,
            say=said.append, state_dir=str(live)))
        self.assertEqual(rc, 2)
        self.assertTrue(any(str(live) in m for m in said))   # 說了是哪個資料夾（中英文都含路徑）
        self.assertFalse((live / "ui-state").exists())       # 什麼都沒建

    def test_state_dir_is_used_as_given(self):
        """--state-dir X：自建 Hub 的狀態就是 X 本身，不是旁邊的 ui-state；連線檔照寫 hub_file。"""
        async def go():
            sd = self.tmp / "mine"
            infos = []
            task, stop = self._run_session(infos, state_dir=str(sd))
            try:
                await until(lambda: infos, what="own hub ready")
                self.assertTrue((sd / "hub.lock").exists())   # 自建 Hub 的鎖就在 X 裡
                self.assertFalse((sd / "ui-state").exists())  # 沒有旁邊的資料夾
                self.assertTrue(self.hub_file.exists())      # 連線檔照寫 hub_file
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
        asyncio.run(asyncio.wait_for(go(), 60))


class UiCommandTests(unittest.TestCase):
    """複查的情境從 `weave ui` 指令本身進去（cli/main.py cmd_ui），不直接呼叫 session.run：
    指令以前用另一套規則找連線檔，直接給 hub_file 的測試漏掉了（正式檔留檔、環境變數、
    --state-dir 改變自建 Hub 的位置）。

    子行程把 hubfile.DEFAULT 指到暫存資料夾（不指名時 `weave ui` 用的就是它），其餘走
    真正的命令列解析與 cmd_ui；正式 Hub 那一格用真的 `weave hub --production` 行程。
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-ui-cmd-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _driver(self, args):
        """`weave <args>` 的子行程：命令列是真的，只是結帳位置換成暫存資料夾。"""
        from tests.support import sandbox_env
        code = ("import sys; sys.path.insert(0, %r); sys.path.insert(0, %r); "
                "from pathlib import Path; from cli import hubfile; from cli.main import main; "
                "hubfile.DEFAULT = Path(%r); sys.argv = ['weave'] + %r; raise SystemExit(main())"
                % (str(ROOT), str(ROOT / "deps" / "edgeweave-sdk"), str(self.tmp / "hub.json"), list(args)))
        env = sandbox_env(self.tmp, EDGEWEAVE_LANG="en", EDGEWEAVE_WORKSPACE=str(self.tmp / "ws"))
        return [sys.executable, "-c", code], env

    def _start(self, args, **kw):
        argv, env = self._driver(args)
        return subprocess.Popen(argv, env={**env, **kw}, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, start_new_session=True)

    @staticmethod
    def _wait_file(path, timeout=60):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if path.exists():
                return True
            time.sleep(0.2)
        return False

    @staticmethod
    def _read(path):
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _stop(proc, timeout=30):
        proc.send_signal(signal.SIGTERM)
        try:
            return proc.wait(timeout=timeout)
        finally:
            if proc.stdout:
                proc.stdout.close()

    @staticmethod
    def _kill(proc):
        if proc.returncode is None:
            proc.kill()
            proc.wait()
        if proc.stdout:
            proc.stdout.close()

    def test_ui_with_a_stale_production_file_starts_its_own_hub_beside_it(self):
        """正式 Hub 當掉留檔後開 `weave ui`（不指名）：自建 Hub 的狀態在連線檔旁邊的
        ui-state，正式檔一個位元都不動，退場也不清掉它。"""
        hub = self.tmp / "hub.json"
        hub.write_text(json.dumps({"host": "127.0.0.1", "port": 1, "token": "stale-token", "pid": DEAD_PID,
                                   "mode": "production", "state_dir": "/nonexistent/state"}), encoding="utf-8")
        before = hub.read_bytes()
        p = self._start(["ui", "--no-vibe"])
        try:
            self.assertTrue(self._wait_file(self.tmp / "hub.json.ui"), "the workbench's own hub file")
            self.assertEqual(hub.read_bytes(), before)                     # 正式檔沒被覆寫
            self.assertTrue((self.tmp / "ui-state" / "hub.lock").exists())  # 狀態在連線檔旁邊
            time.sleep(2)                    # 訊號處理器裝好才停：太早停會被訊號直接打掉
            self.assertEqual(self._stop(p), 0)
        finally:
            self._kill(p)
        self.assertEqual(hub.read_bytes(), before)            # 退場也不清掉正式檔
        self.assertFalse((self.tmp / "hub.json.ui").exists())  # 自己的檔照清

    def test_ui_ignores_the_environment_state_dir_for_its_own_hub(self):
        """設了 EDGEWEAVE_STATE_DIR 也一樣：自建 Hub 的位置不跟著環境走。"""
        envstate = self.tmp / "envstate"
        envstate.mkdir()
        p = self._start(["ui", "--no-vibe"], EDGEWEAVE_STATE_DIR=str(envstate))
        try:
            self.assertTrue(self._wait_file(self.tmp / "hub.json"), "the workbench's own hub file")
            self.assertTrue((self.tmp / "ui-state" / "hub.lock").exists())  # 狀態還在連線檔旁邊
            self.assertEqual(list(envstate.iterdir()), [])                 # 環境指的地方什麼都沒建
            time.sleep(2)
            self.assertEqual(self._stop(p), 0)
        finally:
            self._kill(p)
        self.assertFalse((self.tmp / "hub.json").exists())    # 自己的檔照清

    def test_ui_with_state_dir_keeps_the_hub_file_where_pool_finds_it(self):
        """`weave ui --state-dir X`：連線檔照寫 hub_file（`weave pool` 找得到），只有狀態在 X 裡。"""
        p = self._start(["ui", "--no-vibe", "--state-dir", str(self.tmp / "X")])
        try:
            self.assertTrue(self._wait_file(self.tmp / "hub.json"), "the workbench's own hub file")
            self.assertFalse((self.tmp / "X" / "hub.json").exists())  # 連線檔不在 X 裡
            self.assertTrue((self.tmp / "X" / "hub.lock").exists())   # 狀態在 X 裡
            pool = self._start(["pool"])
            try:
                out, _ = pool.communicate(timeout=60)
            finally:
                if pool.returncode is None:
                    pool.kill()
                    pool.communicate()
            self.assertEqual(pool.returncode, 0, out)
            time.sleep(2)                    # 訊號處理器裝好才停：太早停會被訊號直接打掉
            self.assertEqual(self._stop(p), 0)
        finally:
            self._kill(p)
        self.assertFalse((self.tmp / "hub.json").exists())    # 自己的檔照清

    def test_ui_named_first_follows_the_live_hub_that_comes_later(self):
        """`weave --hub-file F ui` 先開、正式 Hub 後開：和公開版一樣收掉自建 Hub 改接過去。"""
        from tests.support_stop import LiveHub

        async def go():
            async with LiveHub() as hub:
                f = hub.state / "hub.json"
                argv, env = self._driver(["--hub-file", str(f), "ui", "--no-vibe"])
                p = await asyncio.create_subprocess_exec(
                    *argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    start_new_session=True)
                try:
                    await until(lambda: (hubfile.read_raw(f) or {}).get("mode") == "ui",
                                what="the workbench's own Hub")
                    await hub.start()
                    await until(lambda: (hubfile.read_raw(f) or {}).get("pid") == hub.proc.pid
                                and (hubfile.read_raw(f) or {}).get("mode") == "production",
                                what="the Live Hub's claim")
                    await asyncio.sleep(3)                     # 改接（第二代起來）需要一點時間
                    self.assertIsNone(p.returncode)            # 工作台還在，只是換了後端
                    p.send_signal(signal.SIGTERM)
                    out = (await asyncio.wait_for(p.communicate(), 30))[0].decode()
                    self.assertEqual(p.returncode, 0)
                    self.assertIn("so one was started", out)   # 第一代：自建 Hub
                    self.assertIn("Attached to the Hub", out)  # 第二代：改接正式 Hub
                    info = hubfile.read_raw(f)
                    self.assertEqual(info["mode"], "production")
                    self.assertEqual(info["pid"], hub.proc.pid)  # 正式檔還在，不是工作台的
                finally:
                    if p.returncode is None:
                        p.kill()
                        await p.wait()
        asyncio.run(asyncio.wait_for(go(), 180))


if __name__ == "__main__":
    unittest.main()
