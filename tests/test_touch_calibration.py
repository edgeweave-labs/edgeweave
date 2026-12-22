"""觸控校準轉換（tests/fake_device/touchcal.py `apply`／`invert`）：原始座標 ↔ 螢幕座標。

規則（docstring 與 C 版 firmware/node_core/touch_cal.h `ew_tcal_apply`／`ew_tcal_invert` 同一條）：
旗標 {swap, flip_x, flip_y} 先（swap 時）對調兩軸、各自夾進螢幕範圍、再逐軸鏡射。
`invert` 是 `apply` 的反方向：在螢幕範圍內的點，`apply(flags, *invert(flags, x, y)) == (x, y)`
對 8 種旗標組合都成立（假裝置 tests/fake_device/node.py `through_calibration` 靠的就是這條恆等式）。

對照基準有三層，互相獨立：
1. 手算對照表：640×172（3.49 螢幕）下每個組合在角點與內點的期望值，照 docstring 步驟逐格手算。
2. 逐點比對：把 docstring 三步驟另寫一份參考實作，與 `apply`／`invert` 在小尺寸全點、大尺寸取樣點（含越界帶）逐點比對。
3. 恆等式：範圍內任意螢幕點經 invert→apply 回到原點；invert∘apply 在不被夾掉資訊的範圍內（方形全點、矩形非 swap 全點、矩形 swap 的共同範圍）也回到原點。
"""
import itertools
import unittest

from tests.fake_device import touchcal

W, H = 640, 172  # 3.49 螢幕（touch_cal.h 註解的尺寸）
COMBOS = [dict(zip(touchcal.KEYS, bits)) for bits in itertools.product((False, True), repeat=3)]


def ref_apply(flags, raw_x, raw_y, width, height):
    """照 docstring 步驟 1→2→3 直寫的參考實作（與 touchcal.apply 的寫法刻意不同：先取軸再逐軸處理）。"""
    x, y = (raw_y, raw_x) if flags["swap"] else (raw_x, raw_y)
    x = min(max(x, 0), width - 1)
    y = min(max(y, 0), height - 1)
    if flags["flip_x"]:
        x = width - 1 - x
    if flags["flip_y"]:
        y = height - 1 - y
    return x, y


def ref_invert(flags, x, y, width, height):
    """apply 三步驟的逆序：先夾、再鏡射回去（鏡射是自己的逆）、最後（swap 時）對調回去。"""
    x = min(max(x, 0), width - 1)
    y = min(max(y, 0), height - 1)
    if flags["flip_x"]:
        x = width - 1 - x
    if flags["flip_y"]:
        y = height - 1 - y
    return (y, x) if flags["swap"] else (x, y)


# 手算對照表（640×172，順序 = COMBOS：FFF FFT FTF FTT TFF TFT TTF TTT）。
# 例：raw (100, 50)、swap 組合 TFT：a=raw_y=50、b=raw_x=100，flip_y → y=171-100=71，得 (50, 71)。
HAND_APPLY = {
    (100, 50): [(100, 50), (100, 121), (539, 50), (539, 121),
                (50, 100), (50, 71), (589, 100), (589, 71)],
    (0, 0): [(0, 0), (0, 171), (639, 0), (639, 171),
             (0, 0), (0, 171), (639, 0), (639, 171)],
    # raw (639, 171) 在 swap 時 b=639 被夾到 height-1=171，a=171 不動，如 TFF → (171, 171)。
    (639, 171): [(639, 171), (639, 0), (0, 171), (0, 0),
                 (171, 171), (171, 0), (468, 171), (468, 0)],
}
HAND_INVERT = {
    (100, 50): [(100, 50), (100, 121), (539, 50), (539, 121),
                (50, 100), (121, 100), (50, 539), (121, 539)],
    (0, 0): [(0, 0), (0, 171), (639, 0), (639, 171),
             (0, 0), (171, 0), (0, 639), (171, 639)],
    (639, 171): [(639, 171), (639, 0), (0, 171), (0, 0),
                 (171, 639), (0, 639), (171, 0), (0, 0)],
}


class HandTable(unittest.TestCase):
    def test_apply_matches_hand_table_at_640x172(self):
        for raw, expected in HAND_APPLY.items():
            for flags, want in zip(COMBOS, expected):
                with self.subTest(flags=flags, raw=raw):
                    self.assertEqual(touchcal.apply(flags, *raw, W, H), want)

    def test_invert_matches_hand_table_at_640x172(self):
        for screen, expected in HAND_INVERT.items():
            for flags, want in zip(COMBOS, expected):
                with self.subTest(flags=flags, screen=screen):
                    self.assertEqual(touchcal.invert(flags, *screen, W, H), want)

    def test_default_is_the_349_v019_mapping(self):
        # 未校準過的預設：swap=false、flip_x=true、flip_y=false，即 sx = 639 - raw_x、sy = raw_y。
        self.assertEqual(touchcal.DEFAULT, {"swap": False, "flip_x": True, "flip_y": False})
        for raw_x in (0, 1, 320, 638, 639):
            for raw_y in (0, 1, 85, 170, 171):
                self.assertEqual(touchcal.apply(touchcal.DEFAULT, raw_x, raw_y, W, H),
                                 (639 - raw_x, raw_y))


class PointwiseAgainstReference(unittest.TestCase):
    def test_apply_and_invert_match_reference_on_every_point_of_small_sizes(self):
        for width, height in ((1, 1), (2, 3), (13, 7), (37, 23)):
            for flags in COMBOS:
                for raw_x in range(width):
                    for raw_y in range(height):
                        self.assertEqual(touchcal.apply(flags, raw_x, raw_y, width, height),
                                         ref_apply(flags, raw_x, raw_y, width, height))
                        self.assertEqual(touchcal.invert(flags, raw_x, raw_y, width, height),
                                         ref_invert(flags, raw_x, raw_y, width, height))

    def test_apply_and_invert_match_reference_on_sampled_points_at_640x172(self):
        xs = sorted(set(range(0, W, 17)) | {0, 1, W - 2, W - 1})
        ys = sorted(set(range(0, H, 13)) | {0, 1, H - 2, H - 1})
        for flags in COMBOS:
            for raw_x in xs:
                for raw_y in ys:
                    self.assertEqual(touchcal.apply(flags, raw_x, raw_y, W, H),
                                     ref_apply(flags, raw_x, raw_y, W, H))
                    self.assertEqual(touchcal.invert(flags, raw_x, raw_y, W, H),
                                     ref_invert(flags, raw_x, raw_y, W, H))


class Identity(unittest.TestCase):
    def test_apply_after_invert_is_identity_inside_the_screen(self):
        for width, height in ((1, 1), (2, 3), (13, 7), (37, 23)):
            for flags in COMBOS:
                for x in range(width):
                    for y in range(height):
                        raw = touchcal.invert(flags, x, y, width, height)
                        self.assertEqual(touchcal.apply(flags, *raw, width, height), (x, y))

    def test_apply_after_invert_is_identity_on_sampled_points_at_640x172(self):
        xs = sorted(set(range(0, W, 29)) | {0, 1, W - 2, W - 1})
        ys = sorted(set(range(0, H, 19)) | {0, 1, H - 2, H - 1})
        for flags in COMBOS:
            for x in xs:
                for y in ys:
                    raw = touchcal.invert(flags, x, y, W, H)
                    self.assertEqual(touchcal.apply(flags, *raw, W, H), (x, y))

    def test_invert_after_apply_is_identity_where_nothing_is_clamped_away(self):
        # 方形：所有原始點。矩形非 swap：所有原始點。矩形 swap：raw 兩軸都落在共同範圍內才不掉資訊
        # （apply 先 swap 再各自夾，超出共同範圍的部分會被夾掉，反方向救不回）。
        for flags in COMBOS:
            for raw_x in range(16):
                for raw_y in range(16):
                    got = touchcal.invert(flags, *touchcal.apply(flags, raw_x, raw_y, 16, 16), 16, 16)
                    self.assertEqual(got, (raw_x, raw_y))
        for flags in COMBOS:
            if flags["swap"]:
                continue
            for raw_x in range(37):
                for raw_y in range(23):
                    got = touchcal.invert(flags, *touchcal.apply(flags, raw_x, raw_y, 37, 23), 37, 23)
                    self.assertEqual(got, (raw_x, raw_y))
        for flags in COMBOS:
            if not flags["swap"]:
                continue
            for raw_x in range(23):  # min(37, 23)：swap 後兩軸都要進得了對方範圍
                for raw_y in range(23):
                    got = touchcal.invert(flags, *touchcal.apply(flags, raw_x, raw_y, 37, 23), 37, 23)
                    self.assertEqual(got, (raw_x, raw_y))


class Clamp(unittest.TestCase):
    def test_apply_clamps_raw_into_the_screen_before_flipping(self):
        plain = {"swap": False, "flip_x": False, "flip_y": False}
        self.assertEqual(touchcal.apply(plain, -1, H, W, H), (0, H - 1))
        self.assertEqual(touchcal.apply(plain, W, -5, W, H), (W - 1, 0))
        # DEFAULT（flip_x）：先夾再鏡射，越界的左邊夾到 0 → 鏡射到右緣 639；越界右邊夾到 639 → 鏡射到 0。
        self.assertEqual(touchcal.apply(touchcal.DEFAULT, -10, 50, W, H), (639, 50))
        self.assertEqual(touchcal.apply(touchcal.DEFAULT, 700, 50, W, H), (0, 50))
        # swap：raw 在 swap 後才夾，兩軸的上限對調（x 上限是 width、y 上限是 height）。
        swapped = {"swap": True, "flip_x": False, "flip_y": False}
        self.assertEqual(touchcal.apply(swapped, 1000, 1000, W, H), (639, 171))
        self.assertEqual(touchcal.apply(swapped, -3, 9999, W, H), (639, 0))

    def test_invert_clamps_the_screen_point_first(self):
        plain = {"swap": False, "flip_x": False, "flip_y": False}
        self.assertEqual(touchcal.invert(plain, -3, 999, W, H), (0, H - 1))
        flipped = {"swap": False, "flip_x": True, "flip_y": True}
        self.assertEqual(touchcal.invert(flipped, -3, 999, W, H), (639, 0))

    def test_out_of_range_raw_matches_reference_too(self):
        for flags in COMBOS:
            for raw_x, raw_y in ((-3, -3), (W + 2, H + 2), (-1, H + 5), (W + 5, -1)):
                self.assertEqual(touchcal.apply(flags, raw_x, raw_y, W, H),
                                 ref_apply(flags, raw_x, raw_y, W, H))


class Valid(unittest.TestCase):
    def test_keys_and_default_shape(self):
        self.assertEqual(touchcal.KEYS, ("swap", "flip_x", "flip_y"))
        self.assertTrue(touchcal.valid(touchcal.DEFAULT))
        for flags in COMBOS:
            self.assertTrue(touchcal.valid(flags))

    def test_valid_rejects_anything_but_exactly_three_bools(self):
        bad = [
            None,
            "swap",
            {},
            {"swap": False, "flip_x": True},                                            # 少一個
            {"swap": False, "flip_x": True, "flip_y": False, "stored": False},          # 多一個
            {"swap": 0, "flip_x": 1, "flip_y": 0},                                      # 1/0 不是 bool
            {"swap": False, "flip_x": True, "flip_y": None},
            {"swap": False, "flip_x": True, "flip_y": "yes"},
        ]
        for flags in bad:
            with self.subTest(flags=flags):
                self.assertFalse(touchcal.valid(flags))


if __name__ == "__main__":
    unittest.main()
