"""待機頁的上滑解鎖（firmware/ew_system/ew_swipe.c，可攜純函式）：編成 .so 用 ctypes 驗；接進系統層的行為在 tests/test_sys_home.py。

事件種類同契約 TouchKind：1 tap、2 down、3 move、4 up；座標 y 往下遞增，所以「往上」是 y 變小。
"""
import ctypes
import re
import unittest
from pathlib import Path

from tests.support import ROOT, build

TAP, DOWN, MOVE, UP = 1, 2, 3, 4


class Swipe(ctypes.Structure):
    _fields_ = [("active", ctypes.c_uint8), ("fired", ctypes.c_uint8), ("x0", ctypes.c_int16), ("y0", ctypes.c_int16)]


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
        self.assertEqual(ctypes.c_int.in_dll(L, "ew_swipe_up_px").value, 150)
        self.assertEqual(ctypes.c_int.in_dll(L, "ew_swipe_dominance").value, 2)

    def test_tap_does_not_unlock(self):
        g = Gesture()
        self.assertEqual(g.run([(DOWN, 240, 400), (UP, 240, 400), (TAP, 240, 400)]), [0, 0, 0])

    def test_a_tap_alone_without_down_or_up_does_not_unlock(self):
        self.assertEqual(Gesture().run([(TAP, 240, 400)]), [0])

    def test_200px_upward_swipe_unlocks(self):
        g = Gesture()
        res = g.run(drag(240, 600, 240, 400))
        self.assertIn(1, res)

    def test_unlock_fires_once_when_the_threshold_is_crossed_on_move(self):
        g = Gesture()
        res = g.run(drag(240, 600, 240, 400, steps=10))           # 每一步 20 px：第 8 步（動了 160）跨過門檻
        self.assertEqual(sum(res), 1)
        self.assertEqual(res[8], 1)                               # down 是 res[0]，第 8 個 move 是 res[8]
        self.assertEqual(res[-1], 0)                              # 之後的 move、up 都不再觸發

    def test_exactly_150px_unlocks_and_149px_does_not(self):
        self.assertIn(1, Gesture().run([(DOWN, 240, 500), (UP, 240, 350)]))
        self.assertNotIn(1, Gesture().run([(DOWN, 240, 500), (UP, 240, 351)]))

    def test_100px_upward_swipe_does_not_unlock(self):
        self.assertNotIn(1, Gesture().run(drag(240, 600, 240, 500)))

    def test_sideways_swipe_does_not_unlock(self):
        self.assertNotIn(1, Gesture().run(drag(40, 400, 440, 400)))

    def test_downward_swipe_does_not_unlock(self):
        self.assertNotIn(1, Gesture().run(drag(240, 200, 240, 500)))

    def test_diagonal_swipe_needs_vertical_to_dominate(self):
        self.assertNotIn(1, Gesture().run(drag(100, 700, 400, 450)))       # 上 250、橫 300
        self.assertNotIn(1, Gesture().run([(DOWN, 100, 700), (UP, 225, 450)]))      # 上 250、橫 125：剛好 2 倍，不算「大於」
        self.assertIn(1, Gesture().run(drag(100, 700, 120, 450)))          # 上 250、橫 20
        self.assertIn(1, Gesture().run([(DOWN, 100, 700), (UP, 224, 450)]))        # 橫 124：250 > 248

    def test_a_swipe_that_wanders_sideways_then_straightens_still_counts_by_net_displacement(self):
        g = Gesture()
        self.assertIn(1, g.run([(DOWN, 240, 600), (MOVE, 300, 560), (MOVE, 250, 480), (MOVE, 245, 420)]))

    def test_swipe_whose_down_was_lost_still_unlocks(self):
        """觸控同時把晶片從 light sleep 叫醒時，第一個 down 可能沒有送出來：第一個 move 就是起點。"""
        g = Gesture()
        res = g.run(drag(240, 650, 240, 400, with_down=False))
        self.assertIn(1, res)

    def test_lost_down_and_the_first_move_is_the_start_not_the_end(self):
        g = Gesture()
        self.assertEqual(g.run([(MOVE, 240, 600), (MOVE, 240, 520), (UP, 240, 500)]), [0, 0, 0])      # 只動了 100
        g = Gesture()
        self.assertEqual(g.run([(MOVE, 240, 600), (MOVE, 240, 520), (UP, 240, 440)]), [0, 0, 1])       # 160 在 up 才判定

    def test_up_alone_with_no_start_does_nothing(self):
        self.assertEqual(Gesture().run([(UP, 240, 100)]), [0])

    def test_a_new_down_restarts_the_contact(self):
        g = Gesture()
        res = g.run([(DOWN, 240, 700), (MOVE, 240, 600), (DOWN, 240, 300), (MOVE, 240, 250), (UP, 240, 200)])
        self.assertEqual(res, [0, 0, 0, 0, 0])                    # 第二次接觸從 300 起算，只動了 100

    def test_a_contact_that_never_got_its_up_does_not_leak_into_the_next_one(self):
        g = Gesture()
        g.run([(DOWN, 240, 700), (MOVE, 240, 650)])               # up 遺失
        self.assertEqual(g.run([(TAP, 240, 100)]), [0])           # tap 清掉狀態
        self.assertEqual(g.run([(MOVE, 240, 100), (UP, 240, 90)]), [0, 0])      # 新的接觸從 100 起算

    def test_after_unlock_the_rest_of_the_contact_does_not_fire_again(self):
        g = Gesture()
        res = g.run([(DOWN, 240, 700), (MOVE, 240, 500), (MOVE, 240, 300), (UP, 240, 200)])
        self.assertEqual(res, [0, 1, 0, 0])
        self.assertEqual(g.run(drag(240, 700, 240, 500)).count(1), 1)           # 下一次接觸照樣能解鎖

    def test_init_resets_everything(self):
        g = Gesture()
        g.run([(DOWN, 240, 700), (MOVE, 240, 600)])
        g.L.ew_swipe_init(ctypes.byref(g.s))
        self.assertEqual(g.run([(UP, 240, 100)]), [0])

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

    def test_the_system_layer_uses_the_swipe_in_standby_only(self):
        c = (ROOT / "firmware" / "ew_system" / "ew_system.c").read_text(encoding="utf-8")
        i = c.index("case EW_EV_TOUCH:")
        self.assertIn("if (s->standby) {", c[i:i + 400])
        self.assertIn("ew_swipe_feed(&s->swipe, e->kind, e->x, e->y)", c[i:i + 600])


if __name__ == "__main__":
    unittest.main()
