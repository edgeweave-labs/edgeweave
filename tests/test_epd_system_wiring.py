"""局部刷新與殘影債接進系統層（Metalio 顯示優化 T11）：前景 app／系統 app 換畫面時，節點核心拿新畫面和存檔的舊畫面比出改變的外框，
面板（這裡是 edgeweave-sys-host 的假面板）收到的就是那一塊；局部刷新替格子記殘影債，大更新（切面板、開 app、進鎖定畫面）搭便車整頁（快速），
小更新碰到債到頂的格子才整頁，沒有獨立的清殘影刷新；設定頁「清除殘影」的強制整頁是一般整頁。
走的是和韌體同一份 node_core＋ew_system（tests/c/sys_host.c 用記憶體當 NVS／fbstore）；板子的門檻來自 boards/metalio-e-ink4.toml。"""
import unittest

from tests.support_sys import SysHost

SMALL = [300, 500, 60, 40]          # tests/sysapps/t_region 按下一頁鍵翻轉的那個方塊
WHOLE = [0, 0, 480, 800]


def lat_logs(h):
    """系統層每次輸入造成的刷新寫一行 lat（含原因、改變面積、債）。"""
    return [l for l in h.logs if l.startswith("lat ") and not l.startswith("lat summary")]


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

    def test_the_same_tile_flipped_over_and_over_is_washed_by_one_fast_full_refresh_when_its_debt_reaches_the_hard_threshold(self):
        """t_region 每按一下把同一個 60x40 的方塊整個黑白互換：它蓋到的格子每次記 256，到 1024（整格互換 4 次）時，下一次小更新碰到它就整頁（快速），債歸零，之後又是局部。"""
        with SysHost() as h:
            self.launch(h)
            seen = []
            for _ in range(5):
                seen += presents(h.key("vol_up"))
            self.assertEqual([(p["partial"], p["fast"]) for p in seen], [(1, 0)] * 4 + [(0, 1)], seen)
            self.assertEqual(seen[4]["rect"], WHOLE)
            self.assertEqual(h.info()["ghost_max"], 0)                                          # 整頁之後債歸零
            self.assertEqual([p["partial"] for p in presents(h.key("vol_up"))], [1])             # 洗過之後又回到局部
            self.assertIn("why=debt", lat_logs(h)[-2])
            self.assertEqual(h.info()["lat_full_in_use"], 1)                                     # 這是使用中唯一多出來的一次閃

    def test_nothing_is_washed_while_the_user_is_not_doing_anything(self):
        """沒有計時器、沒有閒置後補洗：債再高，使用者不碰、畫面不更新，面板就不動（狀態列自己的小更新不算整頁）。"""
        with SysHost() as h:
            self.launch(h)
            for _ in range(4):
                h.key("vol_up")
            self.assertGreaterEqual(h.info()["ghost_max"], 1024)
            self.assertEqual([p for p in presents(h.step(600000)) if not p["partial"]], [])
            self.assertGreaterEqual(h.info()["ghost_max"], 1024)                                 # 債還在，等下一次真的更新

    def test_a_panel_switch_is_a_large_update_that_carries_the_wash_when_there_is_debt(self):
        """切面板（外框遠超過 40％）：前幾次局部、在同一塊區域留下債；債到 ghost_low（整格互換兩次）之後的那一次切面板搭便車整頁（快速、why＝piggyback），債歸零。"""
        title = {"notify": (36, 60), "home": (100, 60), "apps": (165, 60)}
        with SysHost(shots=True) as h:
            h.cmd("start")
            h.step(5000)
            for name in ("notify", "home", "apps"):
                got = presents(h.touch(*title[name]))
                self.assertEqual([(p["partial"], p["fast"]) for p in got], [(1, 0)], (name, got))   # 債還不到 512：大更新也不閃
            self.assertGreaterEqual(h.info()["ghost_max"], 512)                                  # 同一塊區域換過幾次，債到了低門檻
            second = presents(h.touch(*title["home"]))
            self.assertEqual([(p["partial"], p["fast"], p["rect"]) for p in second], [(0, 1, WHOLE)], second)
            self.assertIn("why=piggyback", lat_logs(h)[-1])
            self.assertEqual(h.info()["ghost_max"], 0)
            self.assertEqual(h.info()["lat_full_in_use"], 0)                                     # 搭便車的整頁不算「使用中多出來的」

    def test_entering_standby_is_a_partial_refresh_with_or_without_debt(self):
        """The lock screen is ambient (nobody operates it): it does not ride a wash along. Only the debt of the tiles it touches can make it a full refresh (tests/test_lock_screen.py)."""
        with SysHost(shots=True) as h:                                                           # no debt: partial
            h.cmd("start")
            h.step(5000)
            self.assertEqual([p["partial"] for p in presents(h.cmd("standby on"))], [1])
        with SysHost(shots=True) as h:                                                           # with debt at the low threshold: still partial, the debt stays
            h.cmd("start")
            h.step(5000)
            for name in ("notify", "home", "apps"):
                h.touch(*{"notify": (36, 60), "home": (100, 60), "apps": (165, 60)}[name])
            got = presents(h.cmd("standby on"))
            self.assertEqual([(p["partial"], p["fast"]) for p in got], [(1, 0)], got)
            self.assertGreaterEqual(h.info()["ghost_max"], 512)
            self.assertEqual([p for p in presents(h.step(600000)) if not p["partial"]], [])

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
