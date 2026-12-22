"""當機證據在 Hub 讀到之前不消失：真的 Hub（nodehealth）＋ Python 假裝置，以及＋ Linux 版 C 節點（firmware/node_core 的同一份程式，證據放在檔案裡，像 coredump 分區）。

這裡驗的是 Hub 與 node_core 的程式，不是真機的 core dump（那要真機：ESP-IDF 的 API 在這裡編不了）。情境是 2026-11-26 metalio-1 v0.2.28 開機當機那次：
節點開機時把摘要寫進遠端 log 就擦掉 dump，Hub 約 20 秒後來讀，開機前段的 log 早被 Wi-Fi 的行擠掉，摘要與 dump 都永久遺失（舊辦法 panic 是空的）。
"""
import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path

from hub import nodehealth
from hub.hub import Hub
from tests.fake_device.node import FakeDevice
from tests.support import build
from tests.support_fw import FwNode

LINES = ["task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d", "bt 0x4200ab12 0x42001234 0x420099aa"]


async def wait_for(pred, seconds=10.0):
    for _ in range(int(seconds / 0.05)):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


class FakeDeviceEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-nh-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_the_summary_reaches_the_hub_although_the_boot_log_was_pushed_out_and_the_device_clears_it_afterwards(self):
        async def go():
            hub = Hub("tok")
            await hub.start()
            nodehealth.NodeHealth(hub, self.tmp)
            n = FakeDevice("waveshare-esp32-s3-epaper-1.54g", "crashy", "tok")
            n.log("=== boot #4 reset=panic kept=0 ===")
            for i in range(700):
                n.log("I (%d) wifi: scan result %d" % (1000 + i, i))     # 開機之後的 Wi-Fi：緩衝（8 KB）裡早沒有分隔行，也沒有節點開機時寫的任何摘要
            n.crash = {"id": 4242, "lines": LINES, "same_image": False}
            n.boot_info = {"reset": "panic", "boot": 4}
            try:
                await n.connect("127.0.0.1", hub.port, wake="timer")
                self.assertTrue(await wait_for(lambda: n.crash is None), "ack_crash never came")
            finally:
                await n.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 30))
        rows = nodehealth.read_resets(self.tmp, "crashy")
        self.assertEqual(len(rows), 1, rows)
        self.assertFalse(rows[0]["boot_line_found"])                  # 舊辦法在這裡什麼都找不到
        self.assertEqual(rows[0]["panic"], LINES)
        self.assertEqual((rows[0]["panic_source"], rows[0]["crash_id"], rows[0]["panic_acked"], rows[0]["crash_same_image"]), ("device", 4242, True, False))

    def test_without_evidence_on_the_device_nothing_is_acknowledged(self):
        async def go():
            hub = Hub("tok")
            await hub.start()
            nodehealth.NodeHealth(hub, self.tmp)
            n = FakeDevice("waveshare-esp32-s3-epaper-1.54g", "quiet", "tok")
            n.boot_info = {"reset": "int_wdt", "boot": 2}
            try:
                await n.connect("127.0.0.1", hub.port, wake="timer")
                self.assertTrue(await wait_for(lambda: nodehealth.read_resets(self.tmp, "quiet")))
            finally:
                await n.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 30))
        row = nodehealth.read_resets(self.tmp, "quiet")[0]
        self.assertEqual((row["panic"], row["panic_source"]), ([], "device"))
        self.assertNotIn("panic_acked", row)


class CNodeEvidence(unittest.TestCase):
    """node_core 在 Linux 上的同一份程式：crash_last／crash_ack 讀寫一個檔案（--crash-file），像 coredump 分區那樣在行程重開之後還在。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-nh-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        build("build/fw/edgeweave-node-host")
        self.crash_file = self.tmp / "coredump.txt"

    def run_node(self, name, crash_text, state):
        async def go():
            hub = Hub("tok")
            await hub.start()
            nodehealth.NodeHealth(hub, state)
            self.crash_file.write_text(crash_text)
            node = FwNode(name, hub.port, token="tok", deep=True, wait_ms=15000, reset="panic", boot=4, extra=("--crash-file", str(self.crash_file)))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                self.assertTrue(await wait_for(lambda: not self.crash_file.exists()), "the device never cleared the record")
            finally:
                await node.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 30))

    def test_the_real_node_core_hands_over_the_summary_and_clears_it_only_after_the_hub_saved_it(self):
        self.run_node("cnode", "4242\n0\n%s\n" % "\n".join(LINES), self.tmp / "state")
        rows = nodehealth.read_resets(self.tmp / "state", "cnode")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["panic"], LINES)
        self.assertEqual((rows[0]["panic_source"], rows[0]["crash_id"], rows[0]["panic_acked"], rows[0]["crash_same_image"]), ("device", 4242, True, False))
        self.assertEqual(rows[0]["boot"], 4)

    def test_a_node_started_without_the_file_hooks_does_not_declare_the_methods_and_the_old_way_runs(self):
        async def go():
            hub = Hub("tok")
            await hub.start()
            nodehealth.NodeHealth(hub, self.tmp / "state2")
            node = FwNode("cold", hub.port, token="tok", deep=True, wait_ms=15000, reset="panic", boot=4)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                from hub import ids
                decl = next(d for d in hub.registry[ids.node_id_for("cold")].caps if d["kind"] == "sys.firmware")
                self.assertNotIn("last_crash", decl["methods"])
                self.assertNotIn("ack_crash", decl["methods"])
                self.assertTrue(await wait_for(lambda: nodehealth.read_resets(self.tmp / "state2", "cold")))
            finally:
                await node.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 30))
        row = nodehealth.read_resets(self.tmp / "state2", "cold")[0]
        self.assertIn(row["panic_source"], (None, "log"))
        self.assertNotIn("panic_acked", row)


if __name__ == "__main__":
    unittest.main()
