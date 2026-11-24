"""待機頁的滑桿解鎖（firmware/ew_system/ew_swipe.c，可攜純函式）：編成 .so 用 ctypes 驗；接進系統層的行為在 tests/test_sys_home.py。

事件種類同契約 TouchKind：1 tap、2 down、3 move、4 up。滑桿的軌道是 ew_swipe.h 的 EW_SLIDER_*（待機 app 照同一組數字畫）：
x 32–448、y 668–732（480x800 螢幕）；起點要在最左 40%（x ≤ 198）、垂直 ±24 px，拖到軌道寬度的 80%（x ≥ 364）才解鎖。
"""
import ctypes
import re
import unittest
from pathlib import Path

from tests.support import ROOT, build

TAP, DOWN, MOVE, UP = 1, 2, 3, 4


class Swipe(ctypes.Structure):
    _fields_ = [("active", ctypes.c_uint8), ("valid", ctypes.c_uint8), ("fired", ctypes.c_uint8), ("x0", ctypes.c_int16), ("y0", ctypes.c_int16)]


def lib():
    L = ctypes.CDLL(str(build("build/libew_swipe.so")))
    L.ew_swipe_init.argtypes = [ctypes.POINTER(Swipe)]
    L.ew_swipe_feed.argtypes = [ctypes.POINTER(Swipe), ctypes.c_int, ctypes.c_int, ctypes.c_int]
    L.ew_swipe_feed.restype = ctypes.c_int
    return L


class Gesture:
    """把一串事件餵給同一個狀態，回傳每一個事件之後的結果（1＝解鎖）。"""

    def __init__(self):
        self.L = lib()
        self.s = Swipe()
        self.L.ew_swipe_init(ctypes.byref(self.s))

    def feed(self, kind, x, y):
        return self.L.ew_swipe_feed(ctypes.byref(self.s), kind, x, y)

    def run(self, events):
        return [self.feed(*e) for e in events]


SX, SY, SW, SH = 32, 668, 416, 64            # 軌道（= ew_swipe.h 的 EW_SLIDER_X/Y/W/H）
MID = SY + SH // 2                           # 軌道正中的 y
KNOB_X = SX + 32                             # 滑塊中心
AT60, AT85 = SX + SW * 60 // 100, SX + SW * 85 // 100


def header_value(name):
    text = (ROOT / "firmware" / "ew_system" / "ew_swipe.h").read_text(encoding="utf-8")
    return int(re.search(r"#define %s (\d+)" % name, text).group(1))


def drag(x0, y0, x1, y1, steps=6, with_down=True, with_up=True):
    """一段接觸：down、幾個 move、up（座標線性內插）。"""
    ev = []
    if with_down:
        ev.append((DOWN, x0, y0))
    for i in range(1, steps + 1):
        ev.append((MOVE, x0 + (x1 - x0) * i // steps, y0 + (y1 - y0) * i // steps))
    if with_up:
        ev.append((UP, x1, y1))
    return ev


class SwipeLogic(unittest.TestCase):
    def test_constants_are_documented_values(self):
        L = lib()
        self.assertEqual(ctypes.c_int.in_dll(L, "ew_swipe_dominance").value, 2)
        self.assertEqual([header_value(n) for n in ("EW_SLIDER_X", "EW_SLIDER_Y", "EW_SLIDER_W", "EW_SLIDER_H")], [SX, SY, SW, SH])
        self.assertEqual([header_value(n) for n in ("EW_SLIDER_MARGIN", "EW_SLIDER_START_PCT", "EW_SLIDER_REACH_PCT")], [24, 40, 80])

    def test_standby_app_draws_the_slider_where_the_gesture_expects_it(self):
        lua = (ROOT / "firmware" / "sysapps" / "standby" / "main.lua").read_text(encoding="utf-8")
        m = re.search(r"local SLIDER = \{ x = (\d+), y = (\d+), w = (\d+), h = (\d+) \}", lua)
        self.assertEqual(tuple(int(v) for v in m.groups()), (SX, SY, SW, SH))
        self.assertEqual(SX + SW, 480 - SX)                       # 兩邊各留 32

    def test_tap_does_not_unlock(self):
        g = Gesture()
        self.assertEqual(g.run([(DOWN, KNOB_X, MID), (UP, KNOB_X, MID), (TAP, KNOB_X, MID)]), [0, 0, 0])      # 輕點滑塊
        self.assertEqual(Gesture().run([(TAP, 240, 400)]), [0])

    def test_knob_to_85_percent_unlocks(self):
        self.assertIn(1, Gesture().run(drag(KNOB_X, MID, AT85, MID)))

    def test_knob_to_60_percent_does_not_unlock(self):
        self.assertNotIn(1, Gesture().run(drag(KNOB_X, MID, AT60, MID)))

    def test_the_threshold_is_exactly_80_percent_of_the_track(self):
        reach = SX + SW * 80 // 100
        self.assertIn(1, Gesture().run([(DOWN, KNOB_X, MID), (UP, reach, MID)]))
        self.assertNotIn(1, Gesture().run([(DOWN, KNOB_X, MID), (UP, reach - 1, MID)]))

    def test_unlock_fires_once_when_the_threshold_is_crossed_on_move(self):
        res = Gesture().run(drag(KNOB_X, MID, SX + SW, MID, steps=10))
        self.assertEqual(sum(res), 1)
        self.assertEqual(res[-1], 0)                              # 到底之後的 move、up 都不再觸發
        self.assertLess(res.index(1), len(res) - 2)               # 在 move 跨過門檻時就解鎖，不等放開

    def test_start_must_be_in_the_left_40_percent_of_the_track(self):
        edge = SX + SW * 40 // 100
        self.assertIn(1, Gesture().run(drag(edge, MID, SX + SW, MID)))
        self.assertNotIn(1, Gesture().run(drag(edge + 1, MID, SX + SW, MID)))
        self.assertNotIn(1, Gesture().run(drag(SX + SW // 2, MID, SX + SW, MID)))        # 從 50% 起
        self.assertNotIn(1, Gesture().run(drag(SX - 10, MID, SX + SW, MID)))             # 軌道左邊之外

    def test_right_to_left_does_not_unlock(self):
        self.assertNotIn(1, Gesture().run(drag(SX + SW - 20, MID, SX + 20, MID)))
        self.assertNotIn(1, Gesture().run(drag(SX + SW, MID, KNOB_X, MID)))

    def test_diagonal_or_mostly_vertical_drag_does_not_unlock(self):
        self.assertNotIn(1, Gesture().run(drag(KNOB_X, MID, AT85, MID - 300)))           # 往右上斜（垂直遠大於水平）
        self.assertNotIn(1, Gesture().run(drag(KNOB_X, MID, KNOB_X + 40, MID - 300)))    # 幾乎垂直
        end = KNOB_X + 300                                                            # 到 x=364（80%）
        self.assertNotIn(1, Gesture().run([(DOWN, KNOB_X, MID - 20), (UP, end, MID - 20 + 150)]))      # |dx| = 2|dy|：剛好 2 倍不算「大於」
        self.assertIn(1, Gesture().run([(DOWN, KNOB_X, MID - 20), (UP, end, MID - 20 + 149)]))         # 稍微平一點就算

    def test_a_drag_outside_the_band_does_not_unlock(self):
        for y in (SY - 25, SY + SH + 24, 400, 100, 790):
            self.assertNotIn(1, Gesture().run(drag(KNOB_X, y, AT85, y)), y)
        for y in (SY - 24, SY + SH + 23):                                          # 帶子上下各放寬 24 px
            self.assertIn(1, Gesture().run(drag(KNOB_X, y, AT85, y)), y)

    def test_a_drag_that_starts_outside_never_counts_even_if_it_wanders_into_the_slider(self):
        g = Gesture()
        self.assertEqual(g.run([(DOWN, KNOB_X, 300), (MOVE, KNOB_X, MID), (MOVE, AT85, MID), (UP, AT85, MID)]), [0, 0, 0, 0])

    def test_lost_down_the_first_move_near_the_knob_is_the_start(self):
        res = Gesture().run(drag(KNOB_X, MID, AT85, MID, with_down=False))
        self.assertIn(1, res)
        self.assertEqual(Gesture().run([(MOVE, SX + SW // 2, MID), (MOVE, AT85, MID), (UP, AT85, MID)]), [0, 0, 0])   # 第一個 move 在 50%：不算

    def test_a_big_jump_is_judged_on_up(self):
        self.assertEqual(Gesture().run([(MOVE, KNOB_X, MID), (MOVE, KNOB_X + 50, MID), (UP, SX + SW, MID)]), [0, 0, 1])

    def test_up_alone_with_no_start_does_nothing(self):
        self.assertEqual(Gesture().run([(UP, SX + SW, MID)]), [0])

    def test_a_new_down_restarts_the_contact(self):
        g = Gesture()
        res = g.run([(DOWN, 400, MID), (MOVE, 440, MID), (DOWN, KNOB_X, MID), (MOVE, KNOB_X + 100, MID), (UP, KNOB_X + 100, MID)])
        self.assertEqual(res, [0, 0, 0, 0, 0])                    # 第一次不在起點區；第二次只拖了一小段

    def test_a_contact_that_never_got_its_up_does_not_leak_into_the_next_one(self):
        g = Gesture()
        g.run([(DOWN, KNOB_X, MID), (MOVE, KNOB_X + 100, MID)])   # up 遺失
        self.assertEqual(g.run([(TAP, 100, 100)]), [0])           # tap 清掉狀態
        self.assertEqual(g.run([(MOVE, 300, MID), (UP, SX + SW, MID)]), [0, 0])      # 新的接觸從 300（> 40%）起算

    def test_after_unlock_the_rest_of_the_contact_does_not_fire_again(self):
        g = Gesture()
        res = g.run([(DOWN, KNOB_X, MID), (MOVE, AT85, MID), (MOVE, SX + SW, MID), (UP, SX + SW, MID)])
        self.assertEqual(res, [0, 1, 0, 0])
        self.assertEqual(g.run(drag(KNOB_X, MID, AT85, MID)).count(1), 1)           # 下一次接觸照樣能解鎖

    def test_init_resets_everything(self):
        g = Gesture()
        g.run([(DOWN, KNOB_X, MID), (MOVE, KNOB_X + 100, MID)])
        g.L.ew_swipe_init(ctypes.byref(g.s))
        self.assertEqual(g.run([(UP, SX + SW, MID)]), [0])

    def test_source_is_portable_and_pure(self):
        for name in ("ew_swipe.c", "ew_swipe.h"):
            text = Path(ROOT / "firmware" / "ew_system" / name).read_text(encoding="utf-8")
            text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
            for bad in (r"esp_", r"freertos", r"FreeRTOS", r"molt", r"driver/", r"\bgpio_"):
                self.assertIsNone(re.search(bad, text), (name, bad))
            self.assertIsNone(re.search(r"(?m)^static\s+(?!const)[^(]*;", text), name)   # 沒有可變的檔案層級狀態


class FirmwareWiring(unittest.TestCase):
    """ESP-IDF 在這裡編不了，接線用原始碼釘住（同 tests/test_metalio_power.py 的做法）。"""
    IDF = ROOT / "firmware" / "idf" / "metalio"

    def code(self, rel):
        text = (self.IDF / rel).read_text(encoding="utf-8")
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        return "\n".join(l.split("//")[0] for l in text.splitlines())

    def test_a_touch_only_wake_does_not_force_the_standby_exit(self):
        c = self.code("main/power_main.cpp")
        i = c.index("if (by == ML_WAKE_TOUCH) {")
        j = c.index("} else if (by != 0) {", i)
        self.assertNotIn("system_standby(0)", c[i:j])
        self.assertNotIn("S.in_standby = false", c[i:j])
        k = c.index("system_standby(0)", j)                       # 其他叫醒（電源鍵、音量、側鍵）照舊補離開
        self.assertGreater(k, j)

    def test_input_only_leaves_standby_when_the_system_layer_did(self):
        c = self.code("main/power_main.cpp")
        self.assertRegex(c, r"if \(S\.in_standby && static_cast<int32_t>\(last_act - S\.standby_enter_ms\) > 0 && !system_in_standby\(\)\)")
        self.assertIn("int system_in_standby(void);", self.code("main/system_main.h"))
        self.assertIn("ew_system_in_standby(g_sys)", self.code("main/system_main.cpp"))

    def test_the_touch_that_woke_the_board_is_not_swallowed_by_the_board_layer(self):
        self.assertIn("input_after_wake(by != ML_WAKE_TOUCH);", self.code("components/metalio_board/board_power.cpp"))
        keys = self.code("components/metalio_board/board_keys.cpp")
        self.assertIn("void input_after_wake(bool swallow_touch) {", keys)
        self.assertIn("touch_after_wake(swallow_touch);", keys)
        self.assertIn("void input_after_wake(bool swallow_touch = true);", self.code("components/metalio_board/include/board_keys.hpp"))

    def test_the_system_layer_uses_the_slider_in_standby_only(self):
        c = (ROOT / "firmware" / "ew_system" / "ew_system.c").read_text(encoding="utf-8")
        i = c.index("case EW_EV_TOUCH:")
        self.assertIn("if (s->standby) {", c[i:i + 400])
        self.assertIn("ew_swipe_feed(&s->swipe, e->kind, e->x, e->y)", c[i:i + 600])


if __name__ == "__main__":
    unittest.main()
