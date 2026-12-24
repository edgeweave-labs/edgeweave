"""hubfile 所有權：工作台自建的 Hub 不得覆寫或清掉正式（production）Hub 的連線檔，
正式 Hub 就緒後工作台要接回，獨立使用模式維持不變。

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
        # The Live Hub's folder of interest is ours and dead here, so the run never depends on the machine's real Live Hub.
        self.env_state = self.tmp / "env-state"
        self.env_state.mkdir()

    def _run_session(self, infos, hub_file=None, **kw):
        stop = asyncio.Event()
        kw.setdefault("state_dir", str(self.env_state))
        hf = hub_file if isinstance(hub_file, hubfile.HubPath) else str(hub_file or self.hub_file)
        task = asyncio.create_task(session.run(
            host="127.0.0.1", port=0, hub_file=hf, vibe=False, say=lambda *a: None,
            ready=lambda url, info: infos.append(dict(info)), stop_event=stop, **kw))
        return task, stop

    def _publish_live(self, folder, hub, token):
        """Publish a Live Hub's file backed by a real listening Hub."""
        hubfile.write({"host": "127.0.0.1", "port": hub.port, "token": token,
                       "pid": os.getpid(), "mode": "production", "state_dir": str(folder)},
                      str(Path(folder) / "hub.json"))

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

    def test_own_session_adopts_the_production_hub_when_it_appears(self):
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
                self._publish_live(self.env_state, hub, token)
                await until(lambda: len(infos) >= 2 and infos[-1]["port"] == hub.port,
                            what="workbench adopting the production Hub")
                self.assertFalse(await self._port_open(own_port))      # 自建 Hub 已收掉
                self.assertTrue(await self._port_open(hub.port))       # 正式 Hub 不被工作台收掉
                live = self.env_state / "hub.json"
                self.assertEqual(json.loads(live.read_text(encoding="utf-8"))["port"], hub.port)
                self.assertFalse(self.hub_file.exists())              # 自建檔已在改接時撤下
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
                if hub is not None:
                    await hub.stop()
                if trace is not None:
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

    def test_workbench_started_first_adopts_the_live_hub_that_starts_later(self):
        """全新電腦：先開工作台（自建 Hub），後開正式 Hub，工作台改接過去。"""
        live_dir = self.tmp / "live"
        live_dir.mkdir()
        async def go():
            infos = []
            task, stop = self._run_session(infos, hub_file=self.tmp / "fore.json", state_dir=live_dir)
            hub = trace = None
            try:
                await until(lambda: infos, what="own hub ready")
                own_port = infos[-1]["port"]
                token = secrets.token_hex(16)
                trace = Trace(str(self.tmp / "live-trace.jsonl"))
                hub = Hub(token, trace=trace)
                await hub.start()
                self._publish_live(live_dir, hub, token)
                await until(lambda: len(infos) >= 2 and infos[-1]["port"] == hub.port,
                            what="workbench adopting the later Live Hub")
                self.assertFalse(await self._port_open(own_port))      # 自建 Hub 已收掉
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
                if hub is not None:
                    await hub.stop()
                if trace is not None:
                    trace.close()
        asyncio.run(asyncio.wait_for(go(), 120))

    def test_own_hub_never_uses_the_live_state_folder(self):
        """weave ui --state-dir DIR（正式 Hub 沒開）：自建 Hub 用 DIR 旁邊的
        ui-state；DIR 的鎖還能被正式 Hub 拿走；正式 Hub 出現後照規則改接。"""
        from hub.deploystate import StateDir
        live_dir = self.tmp / "live"
        live_dir.mkdir()
        async def go():
            infos = []
            task, stop = self._run_session(
                infos, hub_file=live_dir / "hub.json", state_dir=live_dir)
            hub = trace = None
            try:
                await until(lambda: infos, what="own hub ready")
                self.assertFalse((live_dir / "hub.lock").exists())     # 沒佔正式資料夾的鎖
                self.assertTrue((live_dir / "ui-state" / "hub.lock").exists())
                sd = StateDir(live_dir)                                # 正式 Hub 現在還拿得到
                sd.lock()
                try:
                    pass
                finally:
                    sd.unlock()
                token = secrets.token_hex(16)
                trace = Trace(str(self.tmp / "live-trace.jsonl"))
                hub = Hub(token, trace=trace)
                await hub.start()
                self._publish_live(live_dir, hub, token)
                await until(lambda: len(infos) >= 2 and infos[-1]["port"] == hub.port,
                            what="workbench adopting the later Live Hub")
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
                if hub is not None:
                    await hub.stop()
                if trace is not None:
                    trace.close()
        asyncio.run(asyncio.wait_for(go(), 120))

    def test_a_named_hub_file_is_never_switched(self):
        """已指名的 Hub 不改接：正式檔出現也不跟過去。"""
        live_dir = self.tmp / "live"
        live_dir.mkdir()
        named = hubfile.HubPath(str(self.tmp / "named.json"), True)
        async def go():
            infos = []
            task, stop = self._run_session(infos, hub_file=named, state_dir=live_dir)
            hub = trace = None
            try:
                await until(lambda: infos, what="own hub ready")
                own_port = infos[-1]["port"]
                token = secrets.token_hex(16)
                trace = Trace(str(self.tmp / "live-trace.jsonl"))
                hub = Hub(token, trace=trace)
                await hub.start()
                hubfile.write({"host": "127.0.0.1", "port": hub.port, "token": token,
                               "pid": os.getpid(), "mode": "production",
                               "state_dir": str(live_dir)}, str(live_dir / "hub.json"))
                await asyncio.sleep(2.0)                             # 幾個改接週期都過去了
                self.assertEqual(len(infos), 1)                        # 還在自己的 Hub 上
                self.assertTrue(await self._port_open(own_port))
            finally:
                stop.set()
                await asyncio.wait_for(task, 20)
                if hub is not None:
                    await hub.stop()
                if trace is not None:
                    trace.close()
        asyncio.run(asyncio.wait_for(go(), 120))


if __name__ == "__main__":
    unittest.main()
