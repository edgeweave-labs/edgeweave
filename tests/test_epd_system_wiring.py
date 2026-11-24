"""局部刷新接進系統層（Metalio 顯示優化 T11）：前景 app／系統 app 換畫面時，節點核心拿新畫面和存檔的舊畫面比出改變的外框，
面板（這裡是 edgeweave-sys-host 的假面板）收到的就是那一塊，局部到上限／累積面積到了就改快速整頁，設定頁「清除殘影」的強制整頁是一般整頁。
走的是和韌體同一份 node_core＋ew_system（tests/c/sys_host.c 用記憶體當 NVS／fbstore）；板子的刷新旋鈕來自 boards/metalio-e-ink4.toml。"""
import unittest

from tests.support_sys import SysHost

SMALL = [300, 500, 60, 40]          # tests/sysapps/t_region 按下一頁鍵翻轉的那個方塊
WHOLE = [0, 0, 480, 800]


def presents(events):
    return [e for e in events if e["event"] == "present"]


class RegionPartialThroughTheSystemLayer(unittest.TestCase):
    def launch(self, h):
        h.cmd("start")
        h.cmd("launch t_region")

    def test_a_foreground_app_that_changes_a_small_part_gets_exactly_that_rectangle_as_a_partial_refresh(self):
        with SysHost() as h:
            self.launch(h)
            got = presents(h.key("vol_up"))
            self.assertEqual(len(got), 1, got)
            self.assertEqual((got[0]["partial"], got[0]["rect"], got[0]["fast"]), (1, SMALL, 0))

    def test_the_first_picture_after_boot_is_a_full_refresh_and_launching_an_app_is_not_forced_to_be_one(self):
        with SysHost() as h:
            h.cmd("start")
            first = presents(h.events)
            self.assertEqual((first[0]["partial"], first[0]["rect"]), (0, WHOLE))      # 開機後沒有舊畫面可比
            got = presents(h.cmd("launch t_region"))
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["partial"], 1)                                      # partial_area_pct＝100：換頁不因為面積大就整頁

    def test_the_count_cap_turns_the_wash_into_a_fast_full_refresh_and_then_partial_goes_on(self):
        with SysHost() as h:
            self.launch(h)
            seen = []
            for _ in range(8):
                seen += presents(h.key("vol_up"))
            washes = [p for p in seen if not p["partial"]]
            self.assertGreaterEqual(len(washes), 1, seen)
            self.assertTrue(all(w["fast"] == 1 and w["rect"] == WHOLE for w in washes), washes)   # 清殘影的整頁是快速整頁
            i = seen.index(washes[0])
            self.assertTrue(all(p["partial"] and p["rect"] == SMALL for p in seen[:i]), seen)    # 洗之前每一次都只刷那一小塊
            self.assertTrue(seen[i + 1]["partial"], seen)                                       # 洗過之後又回到局部

    def test_the_side_key_no_longer_refreshes_the_panel(self):
        with SysHost() as h:
            self.launch(h)
            self.assertEqual(presents(h.key("side")), [])                     # 側上鍵＝個人助理（測試版模擬帶了假的）：換前景才會畫，這裡先排除掉
        with SysHost(shots=True) as h:
            h.cmd("start")
            h.cmd("launch about")
            self.assertEqual(presents(h.key("side")), [])                     # 沒裝個人助理：什麼都不畫

    def test_the_settings_clear_afterimage_button_does_one_normal_full_refresh(self):
        with SysHost(kv=True) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            got = presents(h.touch(100, 250))                                 # t_settings 的第三列＝呼叫 sys.settings.clear_afterimage
            full = [p for p in got if not p["partial"]]
            self.assertEqual(len(full), 1, got)
            self.assertEqual((full[0]["fast"], full[0]["rect"]), (0, WHOLE))   # 手動清殘影是一般整頁（不是節點自動洗的快速整頁）


if __name__ == "__main__":
    unittest.main()
