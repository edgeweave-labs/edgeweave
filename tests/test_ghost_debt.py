"""殘影債：決策函式（node_refresh_decide）與帳本（node_ghost）的純函式測試。

決策：小更新留局部、大更新搭便車整頁（快速）、小更新碰到債太高的格子才整頁，沒有「連續局部幾次」；
帳本：局部刷新依改變的像素數記到各格，整頁歸零；門檻隨「殘影清除」設定縮放。
這裡驗的是 C 的純函式（經 tests/fake_device/refresh.py 的 ctypes）；節點核心與假裝置怎麼接上去，在 tests/test_epd_refresh.py。
"""
import random
import unittest

from tests.fake_device import refresh as R

W, H = 480, 800
LOW, HARD = 512, 1024                    # Metalio 板子的初值（boards/metalio-e-ink4.toml 的 ghost_low、ghost_hard）
SCREEN = W * H
FULL = (0, 0, W, H)
NONE = (0, 0, 0, 0)
SMALL = (100, 100, 40, 40)               # 0.5% 的整頁
BIG = (0, 0, W, 330)                     # 41.25% 的整頁：剛好超過 40%
BIG_EDGE = (0, 0, W, 320)                # 剛好 40%


class AmbientDecide(unittest.TestCase):
    """refresh = "ambient": a screen nobody operates (the lock screen and the updates that enter and leave it). Nothing rides along; only the debt of the touched tiles forces a full refresh.
    node_refresh_decide is the one place where the hint becomes a mode, and it knows nothing about apps."""

    def d(self, changed=SMALL, mx=0, touched=0, req="ambient", **kw):
        return R.decide(req, True, changed, W, H, kw.pop("hard", HARD), kw.pop("low", LOW), mx, touched, **kw)

    def test_a_large_update_with_debt_does_not_ride_a_wash_along(self):
        auto = self.d(changed=BIG, mx=LOW * 2, touched=0, req="auto", clean_fast=True)
        amb = self.d(changed=BIG, mx=LOW * 2, touched=0, clean_fast=True)
        self.assertEqual(auto["why"], "piggyback")                                       # the same update, asked normally
        self.assertEqual((amb["mode"], amb["rect"], amb["why"], amb["fast"]), ("partial", BIG, "partial", False))

    def test_the_whole_screen_changing_is_still_partial_when_the_board_allows_it(self):
        p = self.d(changed=FULL, mx=LOW, partial_area_pct=100)
        self.assertEqual((p["mode"], p["rect"]), ("partial", FULL))

    def test_only_the_touched_tiles_reaching_the_hard_limit_make_it_a_fast_full_refresh(self):
        p = self.d(changed=SMALL, mx=HARD, touched=HARD, clean_fast=True)
        self.assertEqual((p["mode"], p["rect"], p["why"], p["fast"]), ("full", FULL, "debt", True))
        self.assertEqual(self.d(changed=SMALL, mx=HARD, touched=HARD - 1)["mode"], "partial")
        p = self.d(changed=BIG, mx=HARD * 2, touched=HARD, clean_fast=True)              # a large one is the same: the touched tiles decide
        self.assertEqual((p["mode"], p["why"]), ("full", "debt"))
        self.assertEqual(self.d(changed=BIG, mx=HARD * 2, touched=HARD - 1)["mode"], "partial")      # a high debt elsewhere does not matter

    def test_the_rules_before_it_still_hold(self):
        self.assertEqual(self.d(changed=NONE, mx=HARD)["mode"], "skip")                   # nothing changed: nothing is driven
        self.assertEqual(R.decide("ambient", False, SMALL, W, H, HARD, LOW, 0, 0)["why"], "no_baseline")
        self.assertEqual(self.d(hard=0)["why"], "no_partial")                             # a board without partial refresh
        self.assertEqual(self.d(changed=(0, 0, W, H // 2 + 1), partial_area_pct=50)["why"], "over_half")   # a limit of the board is not ambient's to lift

    def test_a_stronger_request_of_the_app_wins(self):
        self.assertEqual(self.d(req="full")["why"], "forced_full")
        self.assertEqual(self.d(req="partial", changed=FULL, mx=9999, touched=9999)["why"], "forced_partial")

    def test_ambient_is_in_the_contract_and_the_node_accepts_it(self):
        from contract import load
        self.assertIn("ambient", load()["enums"]["RefreshMode"])

    def test_in_one_round_the_strongest_refresh_wins(self):
        self.assertEqual(sorted(R.STRENGTH, key=R.STRENGTH.get), ["auto", "ambient", "partial", "full"])


class Decide(unittest.TestCase):
    def d(self, req="auto", base=True, changed=SMALL, hard=HARD, low=LOW, mx=0, touched=0, **kw):
        return R.decide(req, base, changed, W, H, hard, low, mx, touched, **kw)

    # ---- 先前就有的規則，不受債影響
    def test_forced_full_wins_even_when_nothing_changed(self):
        p = self.d("full", changed=NONE, mx=9999, touched=9999)
        self.assertEqual((p["mode"], p["rect"], p["why"], p["fast"]), ("full", FULL, "forced_full", False))

    def test_no_trusted_old_picture_means_a_full_refresh(self):
        self.assertEqual(self.d(base=False, changed=NONE)["why"], "no_baseline")
        self.assertEqual(self.d("partial", base=False)["why"], "no_baseline")

    def test_identical_picture_is_skipped_whatever_the_debt_is(self):
        p = self.d(changed=NONE, mx=9999, touched=9999)
        self.assertEqual((p["mode"], p["rect"], p["why"]), ("skip", NONE, "unchanged"))

    def test_a_board_without_partial_support_always_refreshes_the_whole_page(self):
        p = self.d(hard=0)
        self.assertEqual((p["mode"], p["why"]), ("full", "no_partial"))
        self.assertEqual(self.d("partial", hard=0)["mode"], "full")

    def test_forced_partial_ignores_debt_and_area(self):
        p = self.d("partial", changed=FULL, mx=9999, touched=9999)
        self.assertEqual((p["mode"], p["rect"], p["why"]), ("partial", FULL, "forced_partial"))

    def test_the_area_gate_of_a_board_comes_before_the_debt_rules(self):
        self.assertEqual(self.d(changed=(0, 0, W, H // 2 + 1), partial_area_pct=50)["why"], "over_half")
        self.assertEqual(self.d(changed=(0, 0, W, H // 2), partial_area_pct=50)["why"], "partial")     # 剛好一半：不算超過
        self.assertEqual(self.d(changed=FULL, partial_area_pct=100)["why"], "partial")                  # 100 以上＝不限

    # ---- 殘影債
    def test_a_small_update_with_low_debt_stays_partial(self):
        for mx, touched in ((0, 0), (LOW - 1, LOW - 1), (HARD - 1, HARD - 1), (HARD * 3, 0)):         # 別處債很高也一樣：沒碰到
            p = self.d(mx=mx, touched=touched)
            self.assertEqual((p["mode"], p["rect"], p["why"], p["fast"]), ("partial", SMALL, "partial", False), (mx, touched))

    def test_a_large_update_with_low_but_nonzero_debt_is_a_fast_full_refresh(self):
        p = self.d(changed=BIG, mx=LOW, touched=0, clean_fast=True)
        self.assertEqual((p["mode"], p["rect"], p["why"], p["fast"]), ("full", FULL, "piggyback", True))
        p = self.d(changed=BIG, mx=LOW + 1, clean_fast=True)
        self.assertEqual(p["why"], "piggyback")

    def test_the_debt_that_triggers_the_piggyback_can_be_anywhere_on_the_screen(self):
        p = self.d(changed=BIG, mx=HARD * 2, touched=0, clean_fast=True)      # 更新碰到的格子沒債、別處有債
        self.assertEqual((p["mode"], p["why"]), ("full", "piggyback"))

    def test_a_large_update_with_no_debt_is_just_a_partial_refresh(self):
        for mx in (0, LOW - 1):
            p = self.d(changed=BIG, mx=mx, clean_fast=True)
            self.assertEqual((p["mode"], p["rect"], p["why"], p["fast"]), ("partial", BIG, "partial", False), mx)
        self.assertEqual(self.d(changed=FULL, mx=0, partial_area_pct=100)["mode"], "partial")      # 全螢幕換內容但沒債：不用閃（Metalio 的 partial_area_pct＝100）

    def test_large_means_at_least_40_percent_of_the_page(self):
        self.assertEqual(self.d(changed=BIG_EDGE, mx=LOW)["why"], "piggyback")             # 剛好 40％算大
        self.assertEqual(self.d(changed=(0, 0, W, 319), mx=LOW)["why"], "partial")         # 39.9％不算
        self.assertEqual(self.d(changed=(0, 0, W, 319), mx=LOW, big_pct=30)["why"], "piggyback")   # 板子 toml 之外可以改面積門檻

    def test_a_small_update_on_a_high_debt_tile_is_a_full_refresh(self):
        p = self.d(mx=HARD, touched=HARD, clean_fast=True)
        self.assertEqual((p["mode"], p["rect"], p["why"], p["fast"]), ("full", FULL, "debt", True))
        self.assertEqual(self.d(mx=HARD, touched=HARD - 1)["why"], "partial")              # 差一點點：還是局部

    def test_cleaning_full_refreshes_are_fast_only_when_the_board_says_so(self):
        self.assertFalse(self.d(changed=BIG, mx=LOW)["fast"])
        self.assertFalse(self.d(mx=HARD, touched=HARD)["fast"])
        self.assertFalse(self.d("full", clean_fast=True)["fast"])                         # 呼叫端要求的整頁、沒有舊畫面都用一般整頁
        self.assertFalse(self.d(base=False, clean_fast=True)["fast"])

    def test_a_large_update_that_also_hits_a_high_debt_tile_is_one_piggyback_full_refresh(self):
        self.assertEqual(self.d(changed=BIG, mx=HARD * 2, touched=HARD * 2)["why"], "piggyback")

    def test_zero_low_threshold_never_cleans_on_zero_debt(self):
        self.assertEqual(self.d(changed=BIG, low=0, mx=0)["why"], "partial")
        self.assertEqual(self.d(changed=BIG, low=0, mx=1)["why"], "piggyback")

    def test_partial_clean_washes_a_screen_that_nobody_is_watching_once_the_debt_is_there(self):
        p = self.d(changed=NONE, mx=LOW, partial_clean=True, clean_fast=True)
        self.assertEqual((p["mode"], p["rect"], p["why"], p["fast"]), ("full", FULL, "clean", True))
        self.assertEqual(self.d(changed=NONE, mx=LOW - 1, partial_clean=True)["why"], "unchanged")   # 沒到低門檻：不洗
        self.assertEqual(self.d(changed=NONE, mx=0, partial_clean=True)["why"], "unchanged")          # 洗完債歸零：再沒變就跳過
        self.assertEqual(self.d(changed=NONE, mx=HARD, partial_clean=False)["why"], "unchanged")      # 沒宣告 partial_clean 的板子不受影響

    def test_the_plan_reports_the_area_and_the_debt_for_the_log(self):
        p = self.d(changed=BIG, mx=77)
        self.assertEqual((p["area_pct"], p["ghost_max"]), (41, 77))
        self.assertEqual(self.d(changed=NONE, mx=5)["area_pct"], 0)

    def test_the_setting_moves_the_thresholds_not_a_count(self):
        """殘影清除 少／平衡／多＝200／100／50％：同一個債，少不洗、平衡剛好洗、多早就洗。"""
        for pct, hard_expect in ((200, 2048), (100, 1024), (50, 512)):
            self.assertEqual(R.limit(HARD, pct), hard_expect)                # 整格互換 8／4／2 次
        levels = (("less", 200), ("balanced", 100), ("more", 50))

        def small(debt):
            return {n: self.d(mx=debt, touched=debt, hard=R.limit(HARD, p), low=R.limit(LOW, p))["why"] for n, p in levels}

        def big(debt):
            return {n: self.d(changed=BIG, mx=debt, hard=R.limit(HARD, p), low=R.limit(LOW, p))["why"] for n, p in levels}
        self.assertEqual(small(700), {"less": "partial", "balanced": "partial", "more": "debt"})
        self.assertEqual(small(1500), {"less": "partial", "balanced": "debt", "more": "debt"})
        self.assertEqual(small(3000), {"less": "debt", "balanced": "debt", "more": "debt"})
        self.assertEqual(big(300), {"less": "partial", "balanced": "partial", "more": "piggyback"})     # 低門檻 1024／512／256
        self.assertEqual(big(600), {"less": "partial", "balanced": "piggyback", "more": "piggyback"})

    def test_limit_rounds_and_never_drops_a_declared_threshold_to_zero(self):
        self.assertEqual(R.limit(1, 50), 1)
        self.assertEqual(R.limit(0, 200), 0)
        self.assertEqual(R.limit(3, 50), 2)          # 1.5 四捨五入
        self.assertEqual(R.limit(100, 100), 100)


class GhostLedger(unittest.TestCase):
    def test_grid_covers_the_screen_in_16_pixel_tiles(self):
        g = R.Ghost.new(W, H)
        self.assertEqual((g.cols, g.rows), (30, 50))
        g2 = R.Ghost.new(800, 480)
        self.assertEqual((g2.cols, g2.rows), (50, 30))
        g3 = R.Ghost.new(100, 33)                      # 不整除：邊緣的格子較小，但還是一格
        self.assertEqual((g3.cols, g3.rows), (7, 3))
        with self.assertRaises(ValueError):
            R.Ghost.new(1600, 1000)                    # 帳本放不下

    def test_each_changed_pixel_is_one_unit_of_debt_in_its_own_tile(self):
        g = R.Ghost.new(W, H)
        old = bytearray(SCREEN)
        new = bytearray(old)
        for x, y in ((5, 5), (6, 5), (15, 15), (16, 16), (479, 799)):       # 前三個在格子 (0,0)，(16,16) 在 (1,1)，最後一個在右下角
            new[y * W + x] = 1
        g.add_diff(old, new, FULL)
        self.assertEqual((g.tile(0, 0), g.tile(1, 1), g.tile(29, 49), g.tile(1, 0)), (3, 1, 1, 0))
        self.assertEqual(g.summary(FULL), (3, 3))

    def test_a_fully_flipped_tile_costs_256_and_repeats_add_up(self):
        g = R.Ghost.new(W, H)
        old = bytearray(SCREEN)
        new = bytearray(old)
        for y in range(32, 48):
            for x in range(64, 80):
                new[y * W + x] = 1
        box = (64, 32, 16, 16)
        g.add_diff(old, new, box)
        self.assertEqual(g.tile(4, 2), 256)
        g.add_diff(new, old, box)                       # 翻回來也算
        self.assertEqual(g.tile(4, 2), 512)
        self.assertEqual(g.summary(NONE), (512, 0))     # 空的外框沒有碰到任何格子

    def test_only_the_box_is_looked_at(self):
        g = R.Ghost.new(W, H)
        old = bytearray(SCREEN)
        new = bytearray(SCREEN)
        new[10 * W + 10] = 1
        new[500 * W + 300] = 1
        g.add_diff(old, new, (0, 0, 32, 32))
        self.assertEqual(g.max(), 1)
        self.assertEqual(g.tile(18, 31), 0)             # box 外面的改變不記（呼叫端給的 box 本來就是改變的外框）

    def test_packed_store_format_gives_the_same_debt_as_the_plain_one(self):
        rng = random.Random(11)
        w, h = 90, 70
        for bpp, colors in ((1, 2), (2, 4), (4, 6)):
            old = bytes(rng.randrange(colors) for _ in range(w * h))
            new = bytearray(old)
            for _ in range(200):
                new[rng.randrange(w * h)] = rng.randrange(colors)
            packed = bytearray((w * h * bpp + 7) // 8)
            for i, v in enumerate(old):
                bit = i * bpp
                packed[bit >> 3] |= v << (bit & 7)
            a, b = R.Ghost.new(w, h), R.Ghost.new(w, h)
            box = (0, 0, w, h)
            a.add_diff(old, new, box)
            b.add_diff_packed(packed, bpp, new, box)
            self.assertEqual(list(a.debt[:a.cols * a.rows]), list(b.debt[:b.cols * b.rows]), "bpp %d" % bpp)
            self.assertGreater(a.max(), 0)

    def test_debt_saturates_instead_of_wrapping(self):
        g = R.Ghost.new(W, H)
        g.fill(65530)
        old = bytearray(SCREEN)
        new = bytearray(SCREEN)
        for y in range(16):
            for x in range(16):
                new[y * W + x] = 1
        g.add_diff(old, new, (0, 0, 16, 16))
        self.assertEqual(g.tile(0, 0), 65535)

    def test_a_full_refresh_clears_the_tiles_it_covers_and_only_those(self):
        g = R.Ghost.new(W, H)
        g.add_rect((0, 0, W, H))
        self.assertEqual(g.summary(FULL), (256, 256))
        g.clear_rect((0, 0, 40, 40))                    # 碰到的格子：(0..2, 0..2)
        self.assertEqual((g.tile(2, 2), g.tile(3, 0), g.tile(0, 3)), (0, 256, 256))
        g.clear_rect(FULL)                              # 整頁：全部歸零
        self.assertEqual(g.summary(FULL), (0, 0))
        g.add_rect((0, 0, 8, 8))
        g.clear_rect(NONE)                              # 空的區域什麼都不清
        self.assertEqual(g.max(), 64)

    def test_summary_separates_the_whole_screen_from_the_tiles_an_update_touches(self):
        g = R.Ghost.new(W, H)
        g.add_rect((192, 400, 10, 10))                  # 格子 (12, 25)：債 100
        g.add_rect((16, 16, 4, 4))                      # 格子 (1, 1)：債 16
        self.assertEqual(g.summary((0, 0, 48, 48)), (100, 16))
        self.assertEqual(g.summary((195, 395, 20, 20)), (100, 100))
        self.assertEqual(g.summary((0, 0, 1, 1)), (100, 0))
        self.assertEqual(g.summary((-50, -50, 60, 60)), (100, 0))        # 外框超出螢幕：只看螢幕內的格子
        self.assertEqual(g.summary((W - 1, H - 1, 500, 500)), (100, 0))

    def test_add_rect_counts_every_pixel_of_the_rect_in_its_tiles(self):
        g = R.Ghost.new(W, H)
        g.add_rect((10, 10, 12, 4))                     # 格子 (0,0) 內 6x4＝24，格子 (1,0) 內 6x4＝24
        self.assertEqual((g.tile(0, 0), g.tile(1, 0)), (24, 24))

    def test_pack_and_unpack_round_trip_and_refuse_a_wrong_length(self):
        g = R.Ghost.new(W, H)
        g.add_rect((0, 0, 100, 100))
        data = g.pack()
        self.assertEqual(len(data), 3000)
        h = R.Ghost.new(W, H)
        self.assertEqual(h.unpack(data), 0)
        self.assertEqual(list(g.debt), list(h.debt))
        self.assertEqual(h.unpack(data[:-1]), -1)
        self.assertEqual(h.unpack(b""), -1)
        self.assertEqual(list(g.debt), list(h.debt))       # 長度不對：帳本不動

    def test_a_ledger_in_use_plays_the_partial_then_clean_story(self):
        """記帳＋決策接起來（node_core 的 present_cycle 做的事）：小更新累積債到高門檻整頁，整頁後歸零。"""
        g = R.Ghost.new(W, H)
        old = bytearray(SCREEN)
        whys = []
        rect = (96, 96, 16, 16)
        for k in range(6):
            new = bytearray(old)
            for y in range(96, 112):
                for x in range(96, 112):
                    new[y * W + x] = (k + 1) & 1               # 這一格每次整個翻轉：每次 +256
            mx, touched = g.summary(rect)
            p = R.decide("auto", True, rect, W, H, HARD, LOW, mx, touched)
            whys.append(p["why"])
            if p["mode"] == "partial":
                g.add_diff(old, new, rect)
            else:
                g.clear_rect(p["rect"])
            old = new
        self.assertEqual(whys[:4], ["partial"] * 4)               # 0 → 256 → 512 → 768 → 1024 的債：整格翻四次，第五次碰到 1024，高門檻到了
        self.assertEqual(whys[4], "debt")
        self.assertEqual(whys[5], "partial")                       # 整頁之後從頭
        self.assertEqual(g.summary(rect), (256, 256))             # 整頁之後第一次局部又記了一次債


if __name__ == "__main__":
    unittest.main()
