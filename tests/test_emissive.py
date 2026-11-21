"""螢幕宣告「自己會發光」（display.scene.spec.emissive）與 app 依它選深色／淺色配色。

驗：契約欄位是選用的（舊宣告照過、型別不對被拒）、板子資料誰是 true、weave.layout.theme 的規則、
touch-bar v2 在 3.49 得到深色場景（模擬節點讀回的像素也是深色）、沒有系統色的螢幕（電子紙）略過，
C 節點（韌體）的宣告帶得出 emissive。
"""
import asyncio
import atexit
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import contract
from cli import imaging
from hub import ids
from sim.node import load_board
from tests.support import ROOT, build
from tests.support_actions import FakeHost, host_catalog
from tests.support_aiq import C6, EPAPER, TOKEN, AiqEnv, shots_dir
from tests.support_fw import FwNode
from tests.test_runtime import SPEC_E, RuntimeCase, cap

TOUCH349 = "waveshare-esp32-s3-touch-lcd-3.49"
HOST349 = "build/fw/edgeweave-node-host-349"
APP = ROOT / "apps" / "touch-bar"
FULL = ["white", "black", "red", "yellow", "green", "blue", "gray"]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


def screen_spec(board_id):
    return next(c["spec"] for c in load_board(board_id)["capability"] if c["kind"] == "display.scene")


def legacy_349_board():
    """3.49 的板子描述，但螢幕規格沒有 emissive（等於還沒重燒的舊韌體宣告的樣子）。"""
    text = (ROOT / "boards" / (TOUCH349 + ".toml")).read_text(encoding="utf-8")
    text, n = re.subn(r"^\s*emissive\s*=.*\n", "", text, flags=re.M)
    assert n == 1
    d = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="emissive-"))
    atexit.register(shutil.rmtree, d, True)
    p = d / "legacy-349.toml"
    p.write_text(text, encoding="utf-8")
    return str(p)


class ContractTests(unittest.TestCase):
    def test_emissive_is_an_optional_bool_in_the_screen_spec(self):
        ck = contract.checker()
        fields = contract.load()["capabilities"]["display.scene"]["spec"]
        base = dict(SPEC_E)
        self.assertNotIn("emissive", base)
        self.assertEqual(ck.fields(fields, base), base)                                   # 舊宣告：沒有這個欄位照過
        self.assertTrue(ck.fields(fields, dict(base, emissive=True))["emissive"])
        self.assertFalse(ck.fields(fields, dict(base, emissive=False))["emissive"])
        with self.assertRaises(ValueError):
            ck.fields(fields, dict(base, emissive="yes"))                                 # 型別不對照樣被拒

    def test_which_boards_declare_it(self):
        self.assertIs(screen_spec(TOUCH349).get("emissive"), True)
        self.assertIs(screen_spec(C6).get("emissive"), True)
        self.assertNotIn("emissive", screen_spec(EPAPER))                                 # 電子紙：不寫＝不發光
        self.assertNotIn("emissive", screen_spec("sim-mono-128x64"))

    def test_the_contract_version_is_unchanged_by_an_optional_field(self):
        self.assertEqual(contract.load()["version"], 0)


class ThemeTests(RuntimeCase):
    def theme(self, spec):
        needs = {"s": {"count": "one", "optional": False,
                       "caps": [cap(1, "display.scene", methods={"show": ["scene"]}, spec=spec)]}}
        r = self.rt('''local weave = require "weave"
          local s = weave.need("s")
          local t = weave.layout.theme(s.spec)
          weave.log(tostring(t.dark), t.bg, t.fg, t.dim, t.accent)''', init={"needs": needs})
        return r.logs(1)[0]

    def test_emissive_color_screen_is_dark(self):
        spec = dict(SPEC_E, palette=FULL, emissive=True)
        self.assertEqual(self.theme(spec), "true black white gray blue")

    def test_not_emissive_or_not_declared_is_the_old_white_on_black(self):
        spec = dict(SPEC_E, palette=FULL)
        self.assertEqual(self.theme(spec), "false white black black blue")                # 沒有 emissive 欄位
        self.assertEqual(self.theme(dict(spec, emissive=False)), "false white black black blue")
        self.assertEqual(self.theme(SPEC_E), "false white black black red")               # 電子紙（無藍、無灰）

    def test_a_palette_that_cannot_make_a_dark_theme_stays_light(self):
        spec = dict(SPEC_E, palette=["white", "red"], emissive=True)                      # 沒有黑：湊不出深色
        self.assertEqual(self.theme(spec).split()[0], "false")

    def test_dark_without_gray_uses_white_for_secondary(self):
        spec = dict(SPEC_E, palette=["white", "black", "red", "yellow"], emissive=True)
        self.assertEqual(self.theme(spec), "true black white white red")


def colors_of(scene):
    return {e["color"] for e in scene["elements"]}


class CalibratedEnv(AiqEnv):
    """3.49 的模擬節點說「校準過了」：touch-bar 不會自動提議觸控校準（那個畫面會蓋掉這裡要看的長條）。"""

    async def make_screen(self, name, board):
        n = await super().make_screen(name, board)
        tp = n.touch_provider() if hasattr(n, "touch_provider") else None
        if tp is not None:
            tp.stored = True
        return n


class TouchBarThemeTests(unittest.TestCase):
    """touch-bar v2 是專為深色發光面板設計的（系統色、黑底）：640×172 且調色盤有系統色的螢幕才畫，其他略過。
    （weave.layout.theme 的規則由 ThemeTests 驗；ai-quota 之類的 app 仍用它。）"""
    SYSTEM = {"white", "gray", "key", "nav", "sub"}

    def last_scene(self, env):
        return env.shows()[-1]["args"]["scene"]

    def test_emissive_lcd_gets_a_dark_scene_and_the_readback_is_dark(self):
        async def go():
            async with CalibratedEnv("all-ok", boards=[TOUCH349], app_dir=APP) as env:
                self.assertEqual(env.app_errors(), [])
                sc = self.last_scene(env)
                self.assertEqual(sc["background"], "black")
                self.assertNotIn("black", colors_of(sc))                 # 字和框都不是黑（黑底上看不到）
                self.assertTrue(colors_of(sc) <= self.SYSTEM, colors_of(sc))
                snap = await env.shot("screen0")
                self.assertEqual((snap["width"], snap["height"]), (640, 172))
                black, white = snap["palette"].index("black"), snap["palette"].index("white")
                n = len(snap["pixels"])
                self.assertGreater(snap["pixels"].count(bytes([black])) / n, 0.4)      # 讀回的畫面是深色
                self.assertLess(snap["pixels"].count(bytes([white])) / n, 0.1)         # 沒有大面積的白
                self.assertEqual(snap["pixels"][0], black)
                env.save("screen0", snap, "touch-bar-lcd349-dark.png")
        run(go())

    def test_selected_key_is_a_white_frame_not_a_white_block(self):
        """選中（功能選單裡目前的功能）是底亮一階加 2 px 白框，不是一塊白。"""
        async def go():
            host = FakeHost()
            async with CalibratedEnv("all-ok", boards=[TOUCH349], app_dir=APP, host_actions=lambda e: host_catalog(e, host)) as env:
                nid = env.nodes["screen0"].client.node_id
                before = self.last_scene(env)
                self.assertEqual({e["color"] for e in before["elements"] if e["kind"] == "rect" and e.get("filled")}, {"nav", "key"})
                r = await env.tool.rpc(nid, "sim", "inject", {"cap": "touch", "value": {"kind": "tap", "x": 44, "y": 87}})   # 功能鍵：開功能選單
                self.assertTrue(r.get("ok"), r)
                await env.settle()
                await env.tick(0.06)                                                                 # 重畫合併：50 ms 視窗過了才送 show
                sc = self.last_scene(env)
                fills = [e for e in sc["elements"] if e["kind"] == "rect" and e.get("filled")]
                self.assertEqual(sorted(e["color"] for e in fills), ["key", "key", "key", "nav", "nav"])    # 返回鍵＋目前的功能是 nav，其餘功能（HOST、SET）是一般鍵
                frames = [e for e in sc["elements"] if e["kind"] == "rect" and not e.get("filled") and e["color"] == "white"]
                self.assertEqual(len(frames), 2)                                                     # 2 px 白框
                self.assertEqual(sc["background"], "black")
        run(go())

    def test_a_screen_without_the_system_colors_is_skipped_not_drawn_wrong(self):
        async def go():
            async with AiqEnv("all-ok", boards=[EPAPER], app_dir=APP) as env:
                self.assertEqual(env.app_errors(), [])
                self.assertEqual(env.shows(), [])
        run(go())

    def test_the_dark_design_does_not_depend_on_the_emissive_declaration(self):
        async def go():
            async with AiqEnv("all-ok", boards=[legacy_349_board()], app_dir=APP) as env:
                self.assertEqual(env.app_errors(), [])
                spec = next(c["spec"] for c in env.hub.directory.nodes[env.nodes["screen0"].client.node_id]["caps"]
                            if c["kind"] == "display.scene")
                self.assertNotIn("emissive", spec)
                self.assertEqual(self.last_scene(env)["background"], "black")
        run(go())


class FirmwareDeclarationTests(unittest.TestCase):
    def test_c_node_declares_emissive_and_touch_bar_draws_dark(self):
        """韌體（3.49 標頭）宣告的規格帶 emissive；Hub 看到的就是它，touch-bar 照它選深色。"""
        from cli import demo
        from hub.apphost import AppHost
        from hub.client import Client
        from hub.hub import Hub

        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("bar", hub.port, binary=str(build(HOST349)))
            tool = Client("tool", "cli", [], TOKEN)
            try:
                await n.start()
                await n.wait_in_pool(hub)
                nid = ids.node_id_for("bar")
                spec = next(c["spec"] for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "display.scene")
                self.assertIs(spec.get("emissive"), True)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                app = AppHost(hub, APP)
                try:
                    await app.start()
                    await demo.settle(hub, quiet=0.4)
                    snap = await tool.rpc(nid, "screen", "snapshot", {})
                    self.assertEqual(snap["pixels"][0], snap["palette"].index("black"))
                    self.assertEqual(hub.trace.find("app_error"), [])
                finally:
                    await app.stop()
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
