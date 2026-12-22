"""800×480 的整張圖走 BorrowLink：一則邏輯訊息可以跨很多 frame，上限是各端自己的設定（不是線格式）。

- show：192,000 bytes 的 image（4 bpp）＋場景的開銷，是一則邏輯訊息，Hub 轉給節點。
- snapshot：節點回讀 idx8 的畫面（每像素 1 byte）是 384,000 bytes，比 show 還大；舊的 256 KiB 上限會讓 Hub 把節點 RESET（LIMIT_EXCEEDED）。
"""
import asyncio
import unittest

from cli import imageconv
from hub.client import Client
from hub.hub import Hub
from link import session
from tests.fake_device.node import FakeDevice
from tests.support_photos import landscape

BIG = "sim-spectra6-800x480"
PAL6 = ["white", "black", "red", "yellow", "green", "blue"]
SHOW_BYTES = 192000 + 200                 # bits 加上 CBOR 信封（場景、RPC 欄位）的概算
SNAPSHOT_BYTES = 800 * 480 + 1024         # idx8 像素加上標頭欄位


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class ImageTransportTests(unittest.TestCase):
    def test_default_message_limit_holds_a_full_800x480_snapshot_and_show(self):
        self.assertGreaterEqual(session.DEFAULT_MAX_MESSAGE, SNAPSHOT_BYTES)
        self.assertGreaterEqual(session.DEFAULT_MAX_MESSAGE, SHOW_BYTES)

    def test_full_screen_image_round_trips_through_hub_and_node(self):
        async def go():
            hub = Hub("tok")
            await hub.start()
            node = FakeDevice(BIG, "big", "tok")
            await node.connect("127.0.0.1", hub.port)
            tool = Client("tool", "cli", [], "tok")
            try:
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                el = imageconv.convert(landscape(), PAL6, None, (800, 480))
                self.assertEqual(len(el["bits"]), 192000)
                r = await tool.rpc(node.client.node_id, "screen", "show", {"scene": {"background": "white", "elements": [el]}})
                self.assertTrue(r["ok"], r)
                snap = await tool.rpc(node.client.node_id, "screen", "snapshot", {})
                self.assertEqual(len(snap["pixels"]), 384000)
                self.assertEqual(snap["pixels"], imageconv.unpack(el["bits"], 800, 480, 4))
                self.assertFalse(hub.trace.find("link_down"))        # 沒有任何連線被 RESET
            finally:
                await tool.close()
                await node.close()
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
