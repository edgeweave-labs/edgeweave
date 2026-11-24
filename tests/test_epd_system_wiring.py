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

    def test_the_count_cap_wash_waits_for_the_user_to_be_idle_and_is_then_one_fast_full_refresh(self):
        """連按八下：每一下都只刷那一小塊（互動中不洗殘影）；使用者閒置 2 秒之後才補洗一次快速整頁，洗過之後又回到局部。"""
        with SysHost() as h:
            self.launch(h)
            seen = []
            for _ in range(8):
                seen += presents(h.key("vol_up"))
            self.assertTrue(all(p["partial"] and p["rect"] == SMALL for p in seen), seen)       # 連按中沒有任何整頁
            self.assertEqual(h.info()["idle_clean_wait"], 2000)                                 # 欠一次洗：還要等 2 秒
            self.assertEqual(presents(h.step(1999)), [])
            washes = presents(h.step(1))
            self.assertEqual(len(washes), 1, washes)
            self.assertEqual((washes[0]["partial"], washes[0]["fast"], washes[0]["rect"]), (0, 1, WHOLE))   # 清殘影的整頁是快速整頁
            self.assertEqual(h.info()["idle_clean_wait"], -1)                                   # 洗過了，不再欠
            self.assertTrue(presents(h.key("vol_up"))[0]["partial"])                            # 洗過之後又回到局部
            self.assertEqual(presents(h.step(60000)), [])                                       # 沒欠就不會自己洗

    def test_spaced_out_taps_never_get_a_full_refresh_in_the_middle_of_use(self):
        """每一下之間隔 3 秒（使用者看一下再點）：點下去的那一次永遠是局部；欠的洗留到閒置之後，一輪最多一次整頁。"""
        with SysHost() as h:
            self.launch(h)
            during = []
            for _ in range(12):
                during += presents(h.key("vol_up"))
                during_idle = presents(h.step(3000))
                self.assertLessEqual(len(during_idle), 1)
                if during_idle:
                    self.assertEqual((during_idle[0]["partial"], during_idle[0]["fast"]), (0, 1))
            self.assertTrue(all(p["partial"] for p in during), during)
            self.assertEqual(h.info()["lat_full_in_use"], 0)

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
