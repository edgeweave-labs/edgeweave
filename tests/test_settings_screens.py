"""設定 app 每一頁的畫面回歸（Metalio 第二波 T9）：和 docs/design/metalio-ui/v0.2.7/ 存的參考圖逐像素相同。
參考圖由同一個工具產生、人工檢視過才存；改了畫面就 EW_UPDATE_REFS=1 重產、再看一次。
選單與各子頁用只有 firmware/sysapps 的版本（和韌體正式版同一組 app）；App 設定頁需要一個有宣告的 app，用測試 app（tests/sysapps/t_settings，名字叫「待辦」）。"""
import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from cli import imaging
from tests.support import ROOT
from tests.support_sys import REFS_CURRENT, SysHost, check_ref
from tests.test_ew_settings import tap

def Host(*opts, **kw):
    """有持久設定（kv）的模擬裝置：設定改了存得下來、reboot 之後還在。"""
    kw.setdefault("kv", True)
    return SysHost(*opts, **kw)


REFS = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.7"
REFS_V029 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.9"      # 側上鍵固定是個人助理、顯示頁多了「清除殘影」按鈕之後重產的三頁
V029 = set()
REFS_V0210 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.10"    # 拿掉畫面上的說明與但書之後重產（設定的每一頁）
V0210 = {"settings", "settings-net", "settings-keys", "settings-display", "settings-power", "settings-notify", "settings-apps", "settings-sys", "settings-app", "settings-app-about"}
REFS_V0212 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.12"    # 首頁改版：通知與全部 App 併進首頁（選單的 App 數變了、App 清單少了一列）、按鍵頁照實機重畫
V0212 = {"settings", "settings-keys", "settings-apps", "settings-app-about"}
REFS_V0217 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.17"    # 按鍵頁的示意圖照實機相片重畫（比例 0.59、1 2 3 在機身下面、側鍵的位置與大小）
V0217 = {"settings-keys"}
REFS_V0219 = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.19"    # PWR-3: the power page has the sync frequency
V0219 = {"settings-power"}
PALETTE = ["white", "black"]
MENU_ROW = {"net": 0, "keys": 1, "display": 2, "power": 3, "notify": 4, "apps": 5, "sys": 6}


def shot(h):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        fb = h.fb(str(Path(d) / "x.fb"))
    return imaging.to_image(480, 800, PALETTE, fb)


def same_as_ref(case, im, name):
    if name in V0217:
        check_ref(case, im, name, REFS_CURRENT, REFS_V0217)       # 前一版是 v0.2.13 資料夾裡的那張
        return
    refs = REFS_V0212 if name in V0212 else REFS_V0210 if name in V0210 else REFS_V029 if name in V029 else REFS
    check_ref(case, im, name, refs, REFS_V0219 if name in V0219 else None)


def open_menu(h):
    h.cmd("start")
    h.cmd("launch settings")


def open_sub(h, name):
    open_menu(h)
    h.touch(200, 108 + MENU_ROW[name] * 80 + 40)
    return shot(h)


class SettingsPages(unittest.TestCase):
    def test_menu(self):
        with Host(shots=True) as h:
            open_menu(h)
            same_as_ref(self, shot(h), "settings")

    def test_each_subpage_matches_its_reference(self):
        for name in MENU_ROW:
            with self.subTest(name), Host(shots=True) as h:
                same_as_ref(self, open_sub(h, name), "settings-" + name)

    def test_apps_list_taps_into_the_app_page(self):
        with Host(shots=True) as h:
            open_menu(h)
            h.touch(200, 108 + 5 * 80 + 40)
            h.touch(200, 108 + 30)                           # 第一個 App（關於本機）
            self.assertEqual(h.info()["fg_id"], "settings")
            same_as_ref(self, shot(h), "settings-app-about")

    def test_app_settings_page_is_drawn_from_declaration(self):
        with Host() as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "open")                                   # 系統 app 打開設定頁、直接停在 t_settings
            self.assertEqual(h.info()["fg_id"], "settings")
            same_as_ref(self, shot(h), "settings-app")

    def test_changing_a_setting_on_the_page_is_stored_and_redrawn(self):
        with Host() as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "open")
            before = h.info()["fb_sha"]
            h.touch(400, 195)                                # 第一項（排序）的第二個選項
            self.assertNotEqual(h.info()["fb_sha"], before)
            h.cmd("launch t_settings")
            self.assertIn("app t_settings: settings sort=加入順序 sound=true every=30 title=我的 legacy=keep", h.logs)

    def test_back_goes_up_one_level_and_left_key_goes_home(self):
        with Host(shots=True) as h:
            open_sub(h, "keys")
            h.touch(30, 70)                                  # 標題左邊的「‹」
            same_as_ref(self, shot(h), "settings")
            h.touch(200, 108 + 40)
            h.key("middle")                                  # 中鍵＝上一層
            same_as_ref(self, shot(h), "settings")
            h.key("left")
            self.assertEqual(h.info()["fg_id"], "home")

    def test_display_page_clear_afterimage_button_does_one_full_refresh(self):
        """顯示頁的「清除殘影」按鈕（真的設定 app）：點一下整頁刷新一次，之後不再自己刷。"""
        with Host(shots=True) as h:
            open_sub(h, "display")
            before = h.info()
            h.touch(120, 242)                                # 「清除殘影」按鈕：選項（96 高）下面第一個積木
            after = h.info()
            self.assertEqual((after["full"], after["full_refreshes"]), (before["full"] + 1, before["full_refreshes"] + 1))
            self.assertEqual(after["fg_id"], "settings")
            h.step(1000)
            self.assertEqual(h.info()["full"], after["full"])

    def test_keys_page_has_no_side_key_choice_and_names_the_assistant(self):
        with Host(shots=True) as h:
            open_sub(h, "keys")
            before = h.info()
            h.touch(240, 520)                                # 原本「側上鍵（4）」分段按鈕的位置：現在是說明文字，點了沒事
            self.assertEqual(h.info()["sysset"], before["sysset"])

    def test_settings_pages_cost_no_failures_or_oversize_scenes(self):
        with Host(shots=True) as h:
            for name in MENU_ROW:
                open_sub(h, name)
                self.assertEqual(h.info()["failures"], 0, name)
                self.assertFalse([x for x in h.logs if "畫面被拒絕" in x], name)

    def test_keys_page_choices_change_the_diagram_legend_and_routing(self):
        with Host(shots=True) as h:
            open_sub(h, "keys")
            a = h.info()["fb_sha"]
            h.touch(380, 442)                                # 音量鍵：調音量
            self.assertEqual(h.info()["sysset"][0], 1)
            self.assertNotEqual(h.info()["fb_sha"], a)


if __name__ == "__main__":
    unittest.main()
