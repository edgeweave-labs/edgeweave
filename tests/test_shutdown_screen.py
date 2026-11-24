"""動態關機畫面與低電量畫面（wave2 T10）：firmware/ew_system/metalio/shutdown_screen.c。

在 edgeweave-sys-host 上跑（和韌體同一份原始碼、同一組字型、同一個場景渲染器），畫面輸出 PNG，和 docs/design/metalio-ui/v0.2.8/ 存的參考圖逐像素相同
（參考圖由同一個工具產生、人工檢視過才存；改了畫面就 EW_UPDATE_REFS=1 重產、再看一次）。版面來自介面設計稿 Shutdown 與原廠 tools/a2i1/bg_shutdown.png（座標待真機核對，
SOURCE.md「還沒在真機驗過」）。原廠兩個 QR code 與品牌字樣拿掉（owner 2026-11-23）。
"""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from cli import imaging
from tests.support import ROOT
from tests.support_sys import SysHost

REFS = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.9"     # 側上鍵改成「助理」之後重產（舊版在 v0.2.8）
PALETTE = ["white", "black"]
SRC = ROOT / "firmware" / "ew_system" / "metalio" / "shutdown_screen.c"
FORBIDDEN = ("owner", "Metalio", "metalio", "E-INK", "E-Ink", "CloudZao", "CLOUD ZAO", "小程序", "使用说明", "使用說明", "QR", "二維碼", "二维码", "掃碼")


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def render(h, kind="user", **kw):
    """在模擬裝置上畫一張；回 (事件, PIL 圖)。"""
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        out = Path(d) / "x.fb"
        args = " ".join("%s=%s" % (k, v) for k, v in kw.items())
        ev = [e for e in h.cmd("shutdown %s %s out=%s" % (kind, args, out)) if e["event"] == "shutdown"][0]
        fb = out.read_bytes() if out.exists() else b""
    im = imaging.to_image(480, 800, PALETTE, fb) if fb else None
    return ev, im


REFS_V0210 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.10"       # 低電量兩張拿掉「即將關機，請充電」「請先充電」之後重產
V0210 = {"lowbatt", "shutdown-lowbatt"}


def same_as_ref(case, im, name):
    refs = REFS_V0210 if name in V0210 else REFS
    ref = refs / (name + ".png")
    if os.environ.get("EW_UPDATE_REFS") == "1" or not ref.exists():
        refs.mkdir(parents=True, exist_ok=True)
        im.save(ref)
        if os.environ.get("EW_UPDATE_REFS") != "1":
            case.fail("參考圖 %s 不存在，已用現在的畫面產生；請人工檢視之後再提交" % ref)
    case.assertEqual(Image.open(ref).convert("RGB").tobytes(), im.convert("RGB").tobytes(), "畫面和 %s 不同（EW_UPDATE_REFS=1 重產後要重新檢視）" % ref)


FULL = dict(time="11,24,22,40", battery=72)


class ShutdownScreen(unittest.TestCase):
    def test_shutdown_png_matches_reference(self):
        with SysHost() as h:
            ev, im = render(h, **FULL)
            self.assertEqual(ev["rc"], 0)
            same_as_ref(self, im, "shutdown")

    def test_shutdown_with_todos_png_matches_reference(self):
        with SysHost() as h:
            ev, im = render(h, todos="回覆房東訊息;買咖啡豆", **FULL)
            self.assertEqual(ev["rc"], 0)
            same_as_ref(self, im, "shutdown-todos")

    def test_shutdown_with_own_volume_keys_png_matches_reference(self):
        with SysHost() as h:
            ev, im = render(h, keymap="vol_own", **FULL)
            same_as_ref(self, im, "shutdown-volkeys")

    def test_low_battery_notice_png_matches_reference(self):
        with SysHost() as h:
            ev, im = render(h, "low_notice", battery=3)
            self.assertEqual(ev["rc"], 0)
            same_as_ref(self, im, "lowbatt")

    def test_low_battery_shutdown_png_matches_reference(self):
        with SysHost() as h:
            ev, im = render(h, "low", time="11,24,22,40", battery=0)
            self.assertEqual(ev["rc"], 0)
            same_as_ref(self, im, "shutdown-lowbatt")

    def test_labels_follow_current_keymap(self):
        with SysHost() as h:
            default, im_d = render(h, **FULL)
            own, im_o = render(h, keymap="vol_own", **FULL)
        # 順序：左、中、右（蓋板）、音量＋、音量－、側上、電源
        self.assertEqual(default["labels"], ["主畫面", "上一頁", "下一頁", "下一頁", "上一頁", "助理", "電源"])
        self.assertEqual(own["labels"], ["主畫面", "上一頁", "下一頁", "音量+", "音量-", "助理", "電源"])
        self.assertNotEqual(im_d.tobytes(), im_o.tobytes())                # 畫面真的跟著變
        for label in own["labels"][:3] + own["labels"][3:5]:
            self.assertIn(label, own["texts"])                             # 標籤都真的畫在畫面上

    def test_the_power_label_and_the_left_key_never_change(self):
        with SysHost() as h:
            for km in ("default", "vol_own"):
                ev, _ = render(h, keymap=km, **FULL)
                self.assertEqual(ev["labels"][0], "主畫面")                 # 左鍵永遠屬於系統
                self.assertEqual(ev["labels"][6], "電源")

    def test_no_qr_or_brand_text(self):
        with SysHost() as h:
            for kind in ("user", "low", "low_notice"):
                ev, _ = render(h, kind, todos="買咖啡豆", **FULL)
                text = "\n".join(ev["texts"])
                for bad in FORBIDDEN:
                    self.assertNotIn(bad, text, (kind, bad))
                # 沒有大於 100×100 的圖像元素：整張畫面只有字（遮罩）、色塊與折線
                self.assertEqual(ev["images"], 0)
                self.assertFalse(ev["max_mask_w"] > 100 and ev["max_mask_h"] > 100, (kind, ev["max_mask_w"], ev["max_mask_h"]))
        src = re.sub(r"(?m)^\s*#\s*include.*$", "", strip_comments(SRC.read_text(encoding="utf-8")))   # 標頭檔名不是畫面上的字
        for bad in FORBIDDEN:
            self.assertNotIn(bad, src, bad)
        self.assertNotIn("WEAVE_ELEM_IMAGE", src)
        self.assertIsNone(re.search(r'"[^"]*owner[^"]*"', src))              # 平台不寫死個人稱呼

    def test_the_title_is_given_by_the_caller_and_defaults_to_pda(self):
        with SysHost() as h:
            d, im_d = render(h, **FULL)
            c, im_c = render(h, title="客廳閱讀器", **FULL)
            long_, _ = render(h, title="這是一個非常非常非常長的裝置名稱所以放不下", **FULL)
        self.assertIn("PDA", d["texts"])
        self.assertIn("客廳閱讀器", c["texts"])
        self.assertNotIn("PDA", c["texts"])
        self.assertIn("PDA", long_["texts"])                                # 放不下就退回預設
        self.assertNotEqual(im_d.tobytes(), im_c.tobytes())
        self.assertEqual(c["missing"], 0)

    def test_the_screen_says_what_the_design_asks_for(self):
        with SysHost() as h:
            ev, _ = render(h, todos="回覆房東訊息", **FULL)
        text = "\n".join(ev["texts"])
        for want in ("已關機", "11/24 22:40", "關機時電量 72%", "關機前的待辦", "回覆房東訊息", "按住電源鍵開機"):
            self.assertIn(want, text)

    def test_no_clock_means_no_time_line_and_no_battery_means_no_battery_line(self):
        with SysHost() as h:
            ev, _ = render(h, battery=-1)
        text = "\n".join(ev["texts"])
        self.assertNotRegex(text, r"\d\d/\d\d \d\d:\d\d")
        self.assertNotIn("關機時電量", text)
        self.assertIn("已關機", text)
        self.assertIn("按住電源鍵開機", text)

    def test_no_todo_provider_means_no_todo_block(self):
        with SysHost() as h:
            ev, _ = render(h, **FULL)
            ev2, _ = render(h, todos="買咖啡豆;繳電費;訂位;第四件不該出現", **FULL)
        self.assertNotIn("關機前的待辦", "\n".join(ev["texts"]))              # 骨架：沒有待辦提供者就不印這一區
        t2 = "\n".join(ev2["texts"])
        self.assertIn("關機前的待辦", t2)
        self.assertIn("訂位", t2)
        self.assertNotIn("第四件不該出現", t2)                                  # 最多三件

    def test_every_character_has_a_glyph_in_the_builtin_font(self):
        with SysHost() as h:
            for kind in ("user", "low", "low_notice"):
                ev, _ = render(h, kind, todos="回覆房東訊息;買咖啡豆", **FULL)
                self.assertEqual(ev["missing"], 0, (kind, ev["texts"]))

    def test_low_battery_reason_is_stated_on_the_final_screen(self):
        with SysHost() as h:
            ev, _ = render(h, "low", **FULL)
        text = "\n".join(ev["texts"])
        self.assertIn("電量過低", text)                      # 原因只用標題說；不寫「請先充電」之類的指示
        self.assertNotIn("請先充電", text)
        self.assertIn("按住電源鍵開機", text)

    def test_the_notice_is_a_title_and_the_percentage_only(self):
        with SysHost() as h:
            ev, _ = render(h, "low_notice", battery=3)
        text = "\n".join(ev["texts"])
        self.assertIn("電量過低", text)
        self.assertIn("3%", text)
        self.assertNotIn("即將關機", text)                   # 說明文字不上畫面（理由寫在 docs/design/metalio-ui.md）
        self.assertNotIn("請充電", text)

    def test_everything_stays_inside_the_screen_and_the_renderer_accepts_it(self):
        with SysHost() as h:
            for kind in ("user", "low", "low_notice"):
                ev, im = render(h, kind, todos="回覆房東訊息;買咖啡豆;繳電費", keymap="vol_own", **FULL)
                self.assertEqual(ev["rc"], 0, kind)
                self.assertEqual(ev["weave"], 0, kind)
                self.assertLessEqual(ev["elements"], 128, kind)            # 螢幕規格的 max_elements
                self.assertEqual(im.size, (480, 800))

    def test_a_too_small_workspace_fails_cleanly_and_leaves_the_framebuffer_alone(self):
        with SysHost() as h:
            ev, im = render(h, work=256, **FULL)
        self.assertLess(ev["rc"], 0)                                       # 錯誤碼，不當機、不寫越界
        self.assertEqual(ev["wrote"], 0)
        self.assertIsNone(im)

    def test_missing_fonts_fail_cleanly(self):
        with SysHost(fonts=False) as h:
            ev, _ = render(h, **FULL)
        self.assertLess(ev["rc"], 0)

    def test_the_workspace_is_small(self):
        h = (ROOT / "firmware" / "ew_system" / "metalio" / "shutdown_screen.h").read_text(encoding="utf-8")
        m = re.search(r"#define EW_SHUTDOWN_WORK_BYTES \(?(\d+)u? \* 1024u?\)?", h)
        self.assertIsNotNone(m)
        self.assertLessEqual(int(m.group(1)), 64)                           # 放 PSRAM，但不浪費
        with SysHost() as h2:
            ev, _ = render(h2, todos="回覆房東訊息;買咖啡豆;繳電費", keymap="vol_own", **FULL)
        self.assertLessEqual(ev["work_used"], int(m.group(1)) * 1024 * 3 // 4)   # 最壞情況也只用到四分之三


class ShutdownScreenSource(unittest.TestCase):
    def test_the_screen_is_drawn_in_c_not_in_lua(self):
        c = strip_comments(SRC.read_text(encoding="utf-8"))
        self.assertIn("weave_render(", c)
        self.assertIn("ew_text_render(", c)
        self.assertNotIn("lua", c.lower())
        self.assertNotIn("rt_", c)

    def test_it_draws_no_more_than_the_declared_workspace_and_never_allocates(self):
        c = strip_comments(SRC.read_text(encoding="utf-8"))
        self.assertIsNone(re.search(r"\b(?:malloc|calloc|realloc|free)\s*\(", c))
        self.assertNotIn("static ew_", c)                                   # 沒有可變的檔案層級狀態

    def test_the_four_right_and_three_bottom_tags_use_the_reference_coordinates(self):
        c = SRC.read_text(encoding="utf-8")
        for y in ("146", "296", "418", "560"):                              # 計畫的參考座標（原廠關機圖）：右側四顆標籤區的上緣
            self.assertIn(y, c)
        for x in ("384", "358"):
            self.assertIn(x, c)
