"""hubfile 所有權：工作台自建的 Hub 不得覆寫或清掉正式（production）Hub 的連線檔。

不改接：工作台啟動時連上誰就一直用誰，之後才起來的正式 Hub 不會自己跟過去
（要接正式 Hub 就重開工作台）；退場時也不清掉別人的連線檔。

重現的線上事故（2026-12-12 開機競速）：三個 unit 同秒啟動時，工作台讀到過期正式檔後
自起 Hub 並覆寫同路徑，正式提供者跟著連錯 Hub，生產目錄永遠缺提供者。
"""
import asyncio
import json
import os
import secrets
import shutil
import tempfile
import unittest
from pathlib import Path

from cli import hubfile
from hub.hub import Hub
from hub.trace import Trace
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

    def test_a_production_hub_that_appears_later_is_not_followed(self):
        """之後才起來的正式 Hub，工作台不自己跟過去：啟動時連上自建 Hub 就一直用它；
        退場時正式 Hub 的連線檔還在（不是工作台寫的，不清）。"""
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
                await asyncio.sleep(1.5)                               # 以前這裡會改接：給足夠的時間
                self.assertEqual(len(infos), 1)                        # 沒有第二代
                self.assertEqual(infos[-1]["port"], own_port)          # 還在自建 Hub 上
                self.assertTrue(await self._port_open(own_port))       # 自建 Hub 還活著
                self.assertTrue(await self._port_open(hub.port))       # 正式 Hub 也不被收掉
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


if __name__ == "__main__":
    unittest.main()
