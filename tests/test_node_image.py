"""image 元素在 C 節點（firmware/node_core 的場景解碼＋scene/weave_scene.c）上和 Python 假裝置的行為一樣。

只用一塊小螢幕（64×40、六色）的假板子：node_core 的 framebuffer 與 RPC 緩衝是編譯時決定的（見 NODE_FB_MAX、NODE_RPC_MAX），
800×480 的整張圖要等 E1002 的板子層決定怎麼配記憶體（SPEC-E1002 的 A 塊），這裡不假裝它做得到。
結果是 Linux 上的 C 節點，不是真機。
"""
import asyncio
import subprocess
import tempfile
import unittest
import sys
from pathlib import Path

from cli import imageconv
from hub.client import Client
from hub.hub import Hub
from tests.fake_device.node import FakeDevice
from tests.support import ROOT, build
from tests.support_fw import FwNode
from tests.support_photos import landscape
from sdk_path import SDK_ROOT  # noqa: E402
from tests.paths import TEST_BOARDS  # noqa: E402

BOARD_SRC = TEST_BOARDS / "sim-spectra6-800x480.toml"
W, H = 64, 40
BL = str(SDK_ROOT / "deps" / "borrowlink")
PAL6 = ["white", "black", "red", "yellow", "green", "blue"]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


class CImageNodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/gen/contract_defs.py")
        cls.tmp = tempfile.TemporaryDirectory(dir="/var/tmp", prefix="edgeweave-imgnode-")
        d = Path(cls.tmp.name)
        text = BOARD_SRC.read_text(encoding="utf-8")
        for a, b in (("sim-spectra6-800x480", "test-image-64x40"), ("width = 800", "width = %d" % W), ("height = 480", "height = %d" % H),
                     ("max_mask_bytes = 48000", "max_mask_bytes = 320"), ("max_image_bytes = 192000", "max_image_bytes = %d" % (W * H // 2))):
            assert a in text, a
            text = text.replace(a, b)
        cls.board = d / "test-image-64x40.toml"
        cls.board.write_text(text, encoding="utf-8")
        hdr = d / "board_img.h"
        subprocess.run([sys.executable, str(SDK_ROOT / "firmware" / "tools" / "gen_board.py"), str(cls.board), str(hdr)], cwd=ROOT, check=True)
        srcs = sorted(str(p) for p in (SDK_ROOT / "firmware" / "node_core").glob("*.c"))
        srcs += [str(SDK_ROOT / x) for x in ("deps/molt/src/logring.c", "scene/weave_scene.c", "scene/font_data.c")] + [
                 BL + "/src/wire.c", BL + "/src/session.c", BL + "/src/binding.c", BL + "/profiles/message.c",
                 BL + "/adapters/common/bl_driver.c", str(SDK_ROOT / "firmware" / "host" / "host_node.c")]
        cls.bin = d / "node-host-img"
        subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic", "-DBOARD_HEADER=\"board_img.h\"",
                        "-I" + str(d), "-I" + str(SDK_ROOT / "firmware" / "node_core"), "-I" + str(SDK_ROOT / "scene"), "-Ibuild/gen", "-I" + BL + "/include", "-I" + BL + "/adapters/common",
                        "-I" + str(SDK_ROOT / "deps" / "molt" / "include")] + srcs + ["-o", str(cls.bin)], cwd=ROOT, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def scene(self):
        el = imageconv.convert(landscape(200, 120), PAL6, None, (W, H))
        return {"background": "white", "elements": [el, {"kind": "rect", "x": 2, "y": 2, "w": 5, "h": 5, "color": "red", "filled": True}]}

    def test_c_node_renders_images_like_the_python_node(self):
        async def go():
            hub = Hub("tok")
            await hub.start()
            py = FakeDevice(str(self.board), "py", "tok")
            await py.connect("127.0.0.1", hub.port)
            c = FwNode("cnode", hub.port, token="tok", binary=self.bin)
            await c.start()
            tool = Client("tool", "cli", [], "tok")
            try:
                await c.wait_in_pool(hub)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                sc = self.scene()
                shots = {}
                for name, node in (("py", py), ("c", c)):
                    r = await tool.rpc(node.client.node_id, "screen", "show", {"scene": sc})
                    self.assertTrue(r["ok"], "%s: %s" % (name, r))
                    shots[name] = await tool.rpc(node.client.node_id, "screen", "snapshot", {})
                self.assertEqual(shots["c"]["pixels"], shots["py"]["pixels"])
                self.assertEqual(shots["c"]["sha256"], shots["py"]["sha256"])
                want = imageconv.unpack(sc["elements"][0]["bits"], W, H, 4)          # 圖的索引；左上角那個 5×5 的紅方塊蓋在圖上面
                px = shots["c"]["pixels"]
                self.assertEqual(px[20 * W + 30], want[20 * W + 30])
                self.assertEqual(px[3 * W + 3], PAL6.index("red"))
                self.assertEqual(px[39 * W + 63], want[39 * W + 63])
                self.assertTrue(len(set(shots["c"]["pixels"])) > 3)
                # 兩邊對壞掉的圖給同一個理由（整份拒絕）
                bad = {"background": "white", "elements": [dict(sc["elements"][0], bpp=3)]}
                for node in (py, c):
                    r = await tool.rpc(node.client.node_id, "screen", "show", {"scene": bad})
                    self.assertFalse(r["ok"])
                    self.assertIn("bad_bpp", r["error"])
                bits = bytearray(sc["elements"][0]["bits"])
                bits[0] = 0x6F                                  # 索引 6 超出六色
                bad = {"background": "white", "elements": [dict(sc["elements"][0], bits=bytes(bits))]}
                for node in (py, c):
                    r = await tool.rpc(node.client.node_id, "screen", "show", {"scene": bad})
                    self.assertIn("bad_pixel_index", r["error"])
            finally:
                await tool.close()
                await c.close()
                await py.close()
                await hub.stop()
        run(go())

    def test_c_node_without_max_image_bytes_rejects_images(self):
        async def go():
            hub = Hub("tok")
            await hub.start()
            c = FwNode("cold", hub.port, token="tok")            # 預設的 host 節點是 200×200 四色電子紙：沒宣告 max_image_bytes
            await c.start()
            tool = Client("tool", "cli", [], "tok")
            try:
                await c.wait_in_pool(hub)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                el = imageconv.convert(landscape(40, 30), ["white", "black", "red", "yellow"], None, (20, 20))
                r = await tool.rpc(c.client.node_id, "screen", "show", {"scene": {"background": "white", "elements": [el]}})
                self.assertFalse(r["ok"])
                self.assertIn("image_unsupported", r["error"])
            finally:
                await tool.close()
                await c.close()
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
