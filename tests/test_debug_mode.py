"""裝置除錯模式（Debug Mode；kb 規格/EdgeWeave-裝置除錯模式，階段 1–2）：
Hub 經 sys.debug 收存裝置 flash 裡的一段除錯 log（hub/debuglog.py）、存好才 ack（比照試開機 log）；
CLI `device debug on|off|status` 與 `device log --session`；Hub 電源紀錄帶 battery_current_ma（PowerRecord.current_ma）給 health 顯示平均電流。

端到端用真的 C 節點（Linux 版，--debug-file 是 flash 檔案、--debug-state 是持久狀態），行程結束＝一次開機收尾。
每一項都在「沒有 sys.debug」的舊程式上會失敗：節點不宣告、Hub 收不到、CLI 沒有指令、health 不顯示電流。
"""
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hub import debuglog, nodehealth
from hub.hub import Hub
from hub.storage import Storage
from tests.support import ROOT, build
from tests.support_fw import FwNode
from tests.test_trial_log import tmpdir, wait_for


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class DebugLogStoreTests(unittest.TestCase):
    """Hub 收存層的單元測試（假 RPC）：分頁讀、存好才 ack、已存好只補 ack、壞掉不存不 ack。"""

    def setUp(self):
        self.td = tmpdir(self)
        self.state = self.td / "hub"

    def fake_logs(self, hub=None):
        logs = debuglog.DebugLogs(hub or mock.Mock(storage=Storage()), self.state, None, None, clock=lambda: 1234.0)
        return logs

    def test_capture_pages_stores_and_acks(self):
        calls = []

        async def rpc(nid, kind, method, args):
            calls.append((kind, method, args))
            if method == "log" and args.get("offset", 0) == 0:
                return {"present": True, "id": 7, "boot": 3, "size": 12, "omitted": 0, "next": 6, "more": True,
                        "lines": ["=== boot #3 ===", "I (1) boot: start"]}
            if method == "log":
                return {"present": True, "id": 7, "boot": 3, "size": 12, "omitted": 0, "next": 12, "more": False,
                        "lines": ["W (2) install: permission denied"]}
            if method == "ack_log":
                return {"ok": True, "cleared": True}
            raise AssertionError(method)

        logs = self.fake_logs()
        logs.rpc, logs.declares = rpc, lambda nid, k, m: True
        entry = go(logs.capture("tnode", 1, "node_up"))
        self.assertIsNotNone(entry)
        self.assertTrue(entry["acked"])
        self.assertEqual(entry["boot"], 3)
        self.assertEqual(entry["lines"], 3)
        self.assertEqual(debuglog.read_log(self.state, "tnode", entry["key"]),
                         ["=== boot #3 ===", "I (1) boot: start", "W (2) install: permission denied"])
        self.assertEqual([c[1] for c in calls], ["log", "log", "ack_log"])

    def test_nothing_present_and_undeclared_both_capture_nothing(self):
        async def rpc(nid, kind, method, args):
            return {"present": False}

        logs = self.fake_logs()
        logs.rpc, logs.declares = rpc, lambda nid, k, m: True
        self.assertIsNone(go(logs.capture("tnode", 1, "node_up")))
        logs.declares = lambda nid, k, m: False
        self.assertIsNone(go(logs.capture("tnode", 1, "node_up")))
        self.assertEqual(debuglog.read_sessions(self.state, "tnode"), [])

    def test_a_failed_page_stores_nothing_and_does_not_ack(self):
        acked = []

        async def rpc(nid, kind, method, args):
            if method == "ack_log":
                acked.append(True)
                return {"ok": True, "cleared": True}
            if args.get("offset", 0) == 0:
                return {"present": True, "id": 9, "boot": 1, "size": 9, "omitted": 0, "next": 5, "more": True, "lines": ["a"]}
            raise RuntimeError("link down")

        logs = self.fake_logs()
        logs.rpc, logs.declares = rpc, lambda nid, k, m: True
        self.assertIsNone(go(logs.capture("tnode", 1, "node_up")))
        self.assertEqual(acked, [])
        self.assertEqual(debuglog.read_sessions(self.state, "tnode"), [])


class HealthCurrentTests(unittest.TestCase):
    def test_power_summary_and_render_carry_current_ma(self):
        from cli import health
        rows = [
            {"at": 1000.0, "boot": 1, "power": {"mv": 4100, "pct": 90, "vbus": False, "current_ma": -120,
                                                "awake_ms": [0, 0, 0, 0], "asleep_ms": 0}},
            {"at": 1600.0, "boot": 1, "power": {"mv": 4050, "pct": 88, "vbus": False, "current_ma": -180,
                                                "awake_ms": [0, 600000, 0, 0], "asleep_ms": 0}},
        ]
        s = health.power_summary(rows, 0)
        self.assertEqual(s["current_ma_avg"], -150.0)
        text = "\n".join(health.render_power(s))
        self.assertIn("-180 mA", text)
        self.assertIn("平均 -150 mA", text)


class EndToEndWithTheRealNode(unittest.TestCase):
    def setUp(self):
        self.td = tmpdir(self)
        build("build/fw/edgeweave-node-host")
        self.flash = self.td / "debug-flash.bin"
        self.dstate = self.td / "debug-state.bin"

    def dbg_node(self, hub):
        return FwNode("tnode", hub.port, token="tok",
                      extra=("--debug-file", str(self.flash), "--debug-state", str(self.dstate)))

    def test_enable_log_reboot_and_hub_collects_the_segment(self):
        state = self.td / "hub"

        async def run_it():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            node = self.dbg_node(hub)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = node.client.node_id
                st = await nh.rpc(nid, "sys.debug", "status", {})
                self.assertFalse(st["enabled"])
                self.assertNotIn("by", st)
                on = await nh.rpc(nid, "sys.debug", "enable", {"minutes": 30, "by": "tester", "from": "cli"})
                self.assertTrue(on["ok"], on)
                self.assertEqual(on["budget_left_min"], 30)
                st = await nh.rpc(nid, "sys.debug", "status", {})
                self.assertTrue(st["enabled"])
                self.assertEqual(st["by"], "tester")
                self.assertEqual(st["from"], "cli")
                for _ in range(30):                                  # 夠量（滿一個 flash page 才會落盤）的 OTA begin/abort：install 流程的 log
                    r = await nh.rpc(nid, "sys.firmware", "begin", {"version": "v9", "size": 4096, "sha256": "00" * 32})
                    self.assertTrue(r["ok"], r)
                    await nh.rpc(nid, "sys.firmware", "abort", {})
                await asyncio.sleep(0.5)                             # 最後幾行寫進 flash（泵跟著 log 走）
            finally:
                await node.close()                                   # 行程結束＝這次開機收尾、泵寫完
            node2 = self.dbg_node(hub)                               # 下一次開機：Hub 在 node_up 時收存上一段
            await node2.start()
            try:
                await node2.wait_in_pool(hub)
                ok = await wait_for(lambda: debuglog.read_sessions(state, "tnode") and debuglog.read_sessions(state, "tnode")[0].get("acked") is True, 15)
                self.assertTrue(ok, "the hub stored and acked the debug segment")
                await asyncio.wait_for(nh.idle(), 10)
                again = await nh.rpc(node2.client.node_id, "sys.debug", "log", {"offset": 0})
                self.assertEqual(again, {"present": False})
            finally:
                await node2.close()
                await hub.stop()
        go(run_it())
        (row,) = debuglog.read_sessions(state, "tnode")
        self.assertTrue(row["acked"])
        self.assertEqual(row["boot"], 1)
        text = debuglog.read_log(state, "tnode", row["key"])
        self.assertTrue(text)
        self.assertTrue(any("ota: begin" in l for l in text), text[:5])   # install 流程的那幾行有被存進 flash 並收上來

    def test_no_secret_reaches_the_log_ring_or_the_flash_debug_log(self):
        """驗收 5（kb 規格/EdgeWeave-裝置除錯模式-階段驗收）：假 token／secret 跑過連線與安裝流程之後，
        sys.log 與 flash 除錯 log 裡都不該出現——它們的讀者一樣可信（Hub 讀 sys.log、flash 段落 Hub 收存）。"""
        secret = "test-value-12345"
        state = self.td / "hub"

        async def run_it():
            hub = Hub(secret)
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            node = FwNode("tnode", hub.port, token=secret,
                          extra=("--debug-file", str(self.flash), "--debug-state", str(self.dstate)))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = node.client.node_id
                await nh.rpc(nid, "sys.debug", "enable", {"minutes": 30, "by": "tester", "from": "cli"})
                for _ in range(30):
                    await nh.rpc(nid, "sys.firmware", "begin", {"version": "v9", "size": 4096, "sha256": "00" * 32})
                    await nh.rpc(nid, "sys.firmware", "abort", {})
                await asyncio.sleep(0.3)
                seen = {}
                after, epoch = -1, 0
                while True:
                    r = await nh.rpc(nid, "sys.log", "tail", {"after": after, "epoch": epoch, "lines": 40})
                    seen.update({t["seq"]: t["text"] for t in r["lines"]})
                    if not r["more"]:
                        break
                    after, epoch = r["next"], r["epoch"]
                self.assertNotIn(secret, "\n".join(seen.values()))
            finally:
                await node.close()
            node2 = FwNode("tnode", hub.port, token=secret,
                           extra=("--debug-file", str(self.flash), "--debug-state", str(self.dstate)))
            await node2.start()
            try:
                await node2.wait_in_pool(hub)
                ok = await wait_for(lambda: debuglog.read_sessions(state, "tnode") and debuglog.read_sessions(state, "tnode")[0].get("acked") is True, 15)
                self.assertTrue(ok)
            finally:
                await node2.close()
                await hub.stop()
        go(run_it())
        (row,) = debuglog.read_sessions(state, "tnode")
        text = "\n".join(debuglog.read_log(state, "tnode", row["key"]))
        self.assertNotIn(secret, text)
        self.assertNotIn(secret.encode(), self.flash.read_bytes())

    def test_a_node_without_the_debug_file_does_not_declare_sys_debug(self):
        state = self.td / "hub"

        async def run_it():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            node = FwNode("tnode", hub.port, token="tok")
            await node.start()
            try:
                await node.wait_in_pool(hub)
                logs = debuglog.DebugLogs(hub, state, nh.rpc, nh._declares)
                self.assertIsNone(await logs.capture("tnode", node.client.node_id, "node_up"))
            finally:
                await node.close()
                await hub.stop()
        go(run_it())


class CliSessionTests(unittest.TestCase):
    def setUp(self):
        self.td = tmpdir(self)

    def weave(self, *args):
        env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "EDGEWEAVE_LANG": "zh-TW", "HOME": str(self.td)}
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), *args], capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def test_log_session_prints_the_latest_stored_segment(self):
        entry = {"key": "debug-00000007-boot3", "at": 1.0, "node": "tnode", "id": 7, "boot": 3, "size": 20,
                 "omitted": 0, "lines": 2, "truncated": False, "file": "debug/debug-00000007-boot3.log",
                 "tail": [], "acked": True, "why": "node_up"}
        debuglog._store(self.td, "tnode", entry, "=== boot #3 ===\nW (2) install: permission denied\n", debuglog.MAX_ENTRIES)
        code, out, err = self.weave("device", "log", "tnode", "--session", "--state-dir", str(self.td))
        self.assertEqual(code, 0, out + err)
        self.assertIn("=== debug debug-00000007-boot3 boot=3 lines=2 ===", out)
        self.assertIn("install: permission denied", out)

    def test_log_session_without_any_segment_says_so(self):
        code, out, err = self.weave("device", "log", "tnode", "--session", "--state-dir", str(self.td))
        self.assertNotEqual(code, 0)
        self.assertIn("沒有存好的除錯 log", out + err)


if __name__ == "__main__":
    unittest.main()
