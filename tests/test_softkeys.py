"""App 自訂軟鍵（sys.softkeys，firmware/ew_system/softkeys.c）：中鍵（2）、右鍵（3）預設只有全域的上一頁／下一頁，
App 設了標籤之後：系統在螢幕最下方的窄帶、正對著那顆實體鍵的位置畫標籤，按那顆鍵送 press 事件（不再是上一頁／下一頁）；沒標籤的鍵照舊全域。
測試用的 app：tests/sysapps/t_softkeys（像一個測驗 app）。畫面參考圖（softkeys.png）在 tests/test_sys_home.py 的 Screens。"""
import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from cli import imaging
from tests.support import ROOT
from tests.support_sys import SysHost

REF = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.12" / "softkeys.png"

STRIP = (0, 764, 480, 36)              # 窄帶：最下面 36 px
KEY2, KEY3 = (190, 766, 100, 34), (350, 766, 100, 34)     # 中鍵（x≈240）、右鍵（x≈400）正上方的標籤範圍（y＝764 是窄帶頂端的細線，不算）


def image(h):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        fb = h.fb(str(Path(d) / "x.fb"))
    return imaging.to_image(480, 800, ["white", "black"], fb)


def black(im, box):
    x, y, w, hh = box
    return sum(1 for v in im.crop((x, y, x + w, y + hh)).convert("L").tobytes() if v < 128)


def log_lines(h, prefix):
    return [l.split(": ", 1)[1] for l in h.logs if l.startswith("app t_softkeys: " + prefix)]


class SoftKeys(unittest.TestCase):
    def host(self):
        h = SysHost()
        self.addCleanup(h.close)
        h.cmd("start")
        h.cmd("launch t_softkeys")
        return h

    def test_set_tells_the_app_its_usable_height(self):
        h = self.host()
        self.assertEqual(log_lines(h, "usable"), ["usable true 764"])        # 有標籤：比 800 矮一條窄帶（36）

    def test_a_labelled_key_sends_a_press_instead_of_previous_or_next(self):
        h = self.host()
        h.key("right")
        h.key("middle")
        h.key("right", "long")
        self.assertEqual(log_lines(h, "softkey"), ["softkey 3 click", "softkey 2 click", "softkey 3 long"])
        self.assertEqual(log_lines(h, "global"), [])                          # 沒有再當成下一頁／上一頁

    def test_down_and_up_of_a_labelled_key_are_swallowed(self):
        h = self.host()
        h.key("right", "down")
        h.key("right", "up")
        self.assertEqual((log_lines(h, "softkey"), log_lines(h, "global")), ([], []))

    def test_volume_keys_stay_global_paging(self):
        """只有蓋板的中鍵與右鍵能自訂；側邊的音量鍵（預設翻頁）還是全域的上一頁／下一頁。"""
        h = self.host()
        h.key("vol_up")
        h.key("vol_down")
        self.assertEqual(log_lines(h, "global"), ["global NEXT click", "global PREV click"])
        self.assertEqual(log_lines(h, "softkey"), [])

    def test_a_key_without_a_label_keeps_its_global_function(self):
        h = self.host()
        h.touch(100, 400)                                                     # 只設右鍵（k3）：中鍵沒有標籤
        h.key("middle")
        h.key("right")
        self.assertEqual(log_lines(h, "global"), ["global PREV click"])
        self.assertEqual(log_lines(h, "softkey"), ["softkey 3 click"])

    def test_clear_gives_the_whole_screen_back_and_the_keys_go_global(self):
        h = self.host()
        h.touch(100, 100)                                                     # 拿掉標籤
        self.assertEqual(log_lines(h, "usable")[-1], "usable true 800")
        h.key("right")
        h.key("middle")
        self.assertEqual(log_lines(h, "global"), ["global NEXT click", "global PREV click"])
        self.assertEqual(log_lines(h, "softkey"), [])

    def test_the_labels_are_drawn_in_the_strip_above_the_physical_keys(self):
        h = self.host()
        im = image(h)
        self.assertGreater(black(im, KEY2), 20)                               # 「完成」在中鍵上方
        self.assertGreater(black(im, KEY3), 20)                               # 「下一題」在右鍵上方
        self.assertGreater(black(im, (0, 764, 480, 1)), 400)                  # 窄帶頂端的細線
        self.assertEqual(black(im, (0, 766, 180, 34)), 0)                     # 其他地方是空的：左鍵不印、標籤之間留白
        self.assertEqual(black(im, (300, 766, 50, 34)), 0)
        # 標籤的中心對著實體鍵（x＝240、400）：左右對稱
        xs = lambda box: [x for x in range(box[0], box[0] + box[2]) if black(im, (x, 764 + 8, 1, 24)) > 0]
        a, b = xs(KEY2), xs(KEY3)
        self.assertLessEqual(abs((a[0] + a[-1]) // 2 - 240), 4)
        self.assertLessEqual(abs((b[0] + b[-1]) // 2 - 400), 4)

    def test_app_content_cannot_cover_the_strip_and_the_strip_does_not_cover_the_content(self):
        h = self.host()
        im = image(h)
        # app 故意畫了一條 y＝788 的黑條：窄帶先擦白，所以看不到它
        self.assertEqual(black(im, (0, 786, 150, 14)), 0)
        self.assertEqual(black(im, (460, 786, 20, 14)), 0)
        # app 貼著可用高度（764）畫的內容完整留著（底邊 y＝764-12＝752）
        self.assertGreater(black(im, (20, 764 - 72, 440, 60)), 500)
        h.touch(100, 100)                                                     # 沒標籤：同一條黑條照常出現，沒有窄帶
        im2 = image(h)
        self.assertGreater(black(im2, (0, 788, 480, 12)), 4000)
        self.assertEqual(black(im2, (190, 766, 100, 20)), 0)

    def test_a_long_label_is_cut_to_eight_characters(self):
        h = self.host()
        h.touch(100, 400)
        im = image(h)
        self.assertEqual(black(im, KEY2), 0)                                  # 沒有 k2 就不畫
        xs = [x for x in range(300, 480) if black(im, (x, 772, 1, 20)) > 0]
        self.assertLessEqual(xs[-1] - xs[0], 8 * 16 + 4)                      # 最多 8 個 16 px 的字寬
        self.assertLessEqual(xs[-1], 478)                                     # 不超出螢幕右緣

    def test_labels_go_away_with_the_app(self):
        h = self.host()
        h.cmd("launch t_keys")
        self.assertEqual(h.info()["fg_id"], "t_keys")
        h.key("right")
        self.assertIn("app t_keys: key NEXT click", h.logs)                   # 別的 app：右鍵照舊是全域的下一頁
        h.cmd("launch t_softkeys")
        self.assertEqual(log_lines(h, "usable"), ["usable true 764", "usable true 764"])    # 回來之後由 app 自己再設

    def test_an_app_that_sets_labels_but_does_not_listen_gets_the_global_keys(self):
        """設了標籤但沒訂閱 press：鍵不能憑空消失，照舊當上一頁／下一頁。"""
        h = SysHost()
        self.addCleanup(h.close)
        h.cmd("start")
        h.cmd("launch t_softkeys_mute")
        h.key("right")
        self.assertTrue(h.log_has("global NEXT click"), h.logs)

    def test_reference_picture(self):
        """一個設了軟鍵標籤的 App（測驗）：最下面的窄帶、「完成」在中鍵上方、「下一題」在右鍵上方；人工檢視過才存。"""
        im = image(self.host())
        if os.environ.get("EW_UPDATE_REFS") == "1" or not REF.exists():
            REF.parent.mkdir(parents=True, exist_ok=True)
            im.save(REF)
            if os.environ.get("EW_UPDATE_REFS") != "1":
                self.fail("參考圖 %s 不存在，已用現在的畫面產生；請人工檢視之後再提交" % REF)
        self.assertEqual(Image.open(REF).convert("RGB").tobytes(), im.convert("RGB").tobytes(), "畫面和 %s 不同（EW_UPDATE_REFS=1 重產後要重新檢視）" % REF)

    def test_the_home_pivot_sets_no_labels(self):
        """首頁用全域的上一頁／下一頁：沒有標籤、沒有窄帶。"""
        h = SysHost(shots=True)
        self.addCleanup(h.close)
        h.cmd("start")
        self.assertEqual(black(image(h), (0, 764, 480, 1)), 0)                # 沒有窄帶頂端的細線（頁點在 y＝768 以下，是首頁自己的）

    def test_softkeys_are_in_the_contract(self):
        import contract
        c = contract.load()["capabilities"]
        self.assertEqual(set(c["sys.softkeys"]["methods"]), {"set", "clear"})
        self.assertIn("press", c["sys.softkeys"]["data"])


if __name__ == "__main__":
    unittest.main()
