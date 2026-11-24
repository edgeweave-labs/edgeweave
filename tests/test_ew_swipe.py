"""待機頁的滑桿解鎖（firmware/ew_system/ew_swipe.c，可攜純函式）：編成 .so 用 ctypes 驗；接進系統層的行為在 tests/test_sys_home.py。

事件種類同契約 TouchKind：1 tap、2 down、3 move、4 up。滑桿的軌道與門檻是 shell 的資料（Metalio 的是 firmware/ew_system/metalio/metalio_shell.h 的 EW_SLIDER_*；待機 app 照同一組數字畫）：
x 32–448、y 668–732（480x800 螢幕）；第一個看到的點要在最左 70%（x ≤ 323）、垂直 ±24 px，拖到軌道寬度的 80%（x ≥ 364），
而且從第一個看到的點起往右至少 100 px、水平壓過垂直才解鎖（light sleep 被觸控叫醒時，前面一段可能沒被看到）。
"""
import ctypes
import re
import unittest
from pathlib import Path

from tests.support import ROOT, build
from tests.support_metalio_shell import metalio_shell
from tests.support_shell import Slider, Swipe

TAP, DOWN, MOVE, UP = 1, 2, 3, 4


def lib():
    L = ctypes.CDLL(str(build("build/libew_swipe.so")))
    L.ew_swipe_init.argtypes = [ctypes.POINTER(Swipe)]
    L.ew_swipe_feed.argtypes = [ctypes.POINTER(Slider), ctypes.POINTER(Swipe), ctypes.c_int, ctypes.c_int, ctypes.c_int]
    L.ew_swipe_feed.restype = ctypes.c_int
    return L


class Gesture:
    """把一串事件餵給同一個狀態，回傳每一個事件之後的結果（1＝解鎖）。"""

    def __init__(self, slider=None):
        self.L = lib()
        self.slider = slider if slider is not None else metalio_shell().lock.slider
        self.s = Swipe()
        self.L.ew_swipe_init(ctypes.byref(self.s))

    def feed(self, kind, x, y):
        return self.L.ew_swipe_feed(ctypes.byref(self.slider), ctypes.byref(self.s), kind, x, y)

    def run(self, events):
        return [self.feed(*e) for e in events]


SX, SY, SW, SH = 32, 668, 416, 64            # 軌道（= metalio_shell.h 的 EW_SLIDER_X/Y/W/H）
MID = SY + SH // 2                           # 軌道正中的 y
KNOB_X = SX + 32                             # 滑塊中心
AT60, AT85 = SX + SW * 60 // 100, SX + SW * 85 // 100


def header_value(name):
    text = (ROOT / "firmware" / "ew_system" / "metalio" / "metalio_shell.h").read_text(encoding="utf-8")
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
        self.assertEqual([header_value(n) for n in ("EW_SLIDER_MARGIN", "EW_SLIDER_START_PCT", "EW_SLIDER_REACH_PCT", "EW_SLIDER_MIN_TRAVEL_PX")], [24, 70, 80, 100])
        g = metalio_shell().lock.slider            # 系統層讀的是 shell 的資料：它就是上面這組數字
        self.assertEqual((g.x, g.y, g.w, g.h, g.margin, g.start_pct, g.reach_pct, g.min_travel_px), (SX, SY, SW, SH, 24, 70, 80, 100))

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

    def test_first_seen_point_must_be_in_the_left_70_percent_of_the_track(self):
        edge = SX + SW * 70 // 100                                # 323
        self.assertIn(1, Gesture().run(drag(edge - 100, MID, SX + SW, MID)))           # 70% 以內、往右 ≥ 100 px
        self.assertNotIn(1, Gesture().run(drag(edge + 1, MID, SX + SW, MID)))          # 超過 70%：整段不算
        self.assertNotIn(1, Gesture().run(drag(SX + SW - 20, MID, SX + SW, MID)))      # 起點已經在最右邊
        self.assertNotIn(1, Gesture().run(drag(SX - 10, MID, SX + SW, MID)))           # 軌道左邊之外

    def test_a_drag_whose_start_was_lost_still_counts_from_the_middle_of_the_track(self):
        """light sleep 被觸控叫醒：手指碰到到觸控晶片第一次讀得到座標之間已經滑了一段，第一個看到的點在軌道中段。"""
        for first in (SX + SW * 30 // 100, SX + SW // 2, SX + SW * 55 // 100):
            with self.subTest(first=first):
                self.assertIn(1, Gesture().run(drag(first, MID, SX + SW, MID, with_down=False)), "first move")
                self.assertIn(1, Gesture().run(drag(first, MID, SX + SW, MID)), "first down")

    def test_it_needs_at_least_100_px_of_rightward_travel(self):
        reach = SX + SW * 80 // 100                               # 364
        self.assertIn(1, Gesture().run([(DOWN, reach - 100, MID), (UP, reach, MID)]))
        self.assertNotIn(1, Gesture().run([(DOWN, reach - 99, MID), (UP, reach, MID)]))
        self.assertNotIn(1, Gesture().run([(DOWN, reach - 40, MID), (MOVE, reach + 20, MID), (UP, SX + SW, MID)]))   # 從 324 起：已經超過 70%（323），整段不算
        self.assertIn(1, Gesture().run([(DOWN, SX + 200, MID), (MOVE, SX + SW, MID)]))                              # 從 232 到 448＝216 px

    def test_the_travel_is_measured_from_the_first_seen_point_not_from_the_knob(self):
        # 從 260 起（軌道的 55%）到 364（80%）：104 px，夠；從 280 起到 364：84 px，不夠
        self.assertIn(1, Gesture().run([(MOVE, 260, MID), (MOVE, 364, MID)]))
        self.assertNotIn(1, Gesture().run([(MOVE, 280, MID), (MOVE, 364, MID), (UP, 364, MID)]))

    def test_a_tap_or_a_jitter_anywhere_on_the_track_never_unlocks(self):
        for x in (KNOB_X, SX + SW // 2, SX + SW * 70 // 100, SX + SW - 10):
            self.assertNotIn(1, Gesture().run([(DOWN, x, MID), (UP, x, MID), (TAP, x, MID)]), x)
            self.assertNotIn(1, Gesture().run([(DOWN, x, MID), (MOVE, x + 6, MID + 3), (UP, x + 6, MID + 3), (TAP, x, MID)]), x)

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
        self.assertEqual(Gesture().run([(MOVE, SX + SW * 85 // 100, MID), (MOVE, SX + SW, MID), (UP, SX + SW, MID)]), [0, 0, 0])   # 第一個 move 已經在 85%：不算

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
        self.assertEqual(g.run([(MOVE, 400, MID), (UP, SX + SW, MID)]), [0, 0])      # 新的接觸從 400（> 70%）起算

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

    def test_a_touch_wake_leaves_the_lock_to_the_system_layer(self):
        """A touch (or an unknown source that was already gone when it was read) wakes the device: the power loop does not unlock and asks for nothing; only the power key tells the system layer (system_power_wake: unlock, never lock)."""
        c = self.code("main/power_main.cpp")
        i = c.index("if ((by & ML_WAKE_POWER) != 0) {")
        j = c.index("}", c.index("system_power_wake()", i))
        self.assertIn("system_power_wake()", c[i:j])
        self.assertNotIn("system_power_wake()", c[:i][c[:i].index("void do_light_sleep("):])      # 在這之前（觸控分支、睡前）沒有解鎖請求
        self.assertNotIn("vTaskDelay", c[i:j])                                                    # no timing guess about the order of events: the event is ordered by the system layer's queue

    def test_the_power_key_short_press_is_forwarded_and_never_decided_in_the_power_loop(self):
        """A short press goes to the system layer as an input (ew_system_power_click); the power loop reads no lock state for it, has no policy input for it, and the long press stays a shutdown."""
        c = self.code("main/power_main.cpp")
        loop = c[c.index("while (board::sys_key_poll("):]
        loop = loop[:loop.index("const bool ota")]
        self.assertIn("system_power_click()", loop)
        self.assertNotIn("locked", loop)
        self.assertIn("long_press = true", loop)
        for gone in ("power_down_in_standby", "in.power_click", "click = true", "system_standby("):
            self.assertNotIn(gone, c, gone)
        self.assertIn("system_request_lock()", c)                                                 # the idle lock is the only lock the power loop asks for
        self.assertNotIn("system_standby(", self.code("main/system_main.h"))
        self.assertIn("ew_system_power_click(g_sys)", self.code("main/system_main.cpp"))

    def test_the_power_loop_keeps_no_copy_of_the_lock(self):
        """鎖定只有系統層擁有：電源迴圈每一輪問 system_lock_state，沒有自己的 in_standby／進待機時間。"""
        c = self.code("main/power_main.cpp")
        self.assertIn("system_lock_state(&lock_since)", c)
        for gone in ("S.in_standby", "standby_enter_ms", "system_in_standby", "wake_user"):
            self.assertNotIn(gone, c, gone)
        self.assertIn("int system_lock_state(uint32_t *since_ms);", self.code("main/system_main.h"))
        self.assertIn("ew_system_lock_state(g_sys, since_ms)", self.code("main/system_main.cpp"))
        self.assertNotIn("system_in_standby", self.code("main/system_main.h"))

    def test_wifi_follows_the_lock_not_the_wake(self):
        """A touch that does not unlock brings up no Wi-Fi: a user wake does not call radio_up; unlocking does; of the timer wakes only the sync window does (a minute tick never starts the radio)."""
        c = self.code("main/power_main.cpp")
        d = c[c.index("void do_light_sleep("):c.index("uint32_t standby_ms(")]
        self.assertEqual(d.count("radio_up()"), 2)                     # not slept; the sync window of a timer wake. A user wake (touch, power key) opens nothing
        i = d.index("if (ew_power_sync_due(")
        self.assertIn("radio_up();", d[i:i + 200])                     # the only radio_up of a timer wake is under the sync-due test
        self.assertLess(d.index("if (by == 0) {"), i)
        t = c[c.index("void power_task("):]
        self.assertRegex(t, r"if \(!locked\) \{[^}]*radio_up\(\);")

    def test_the_reconnect_handler_leaves_a_wifi_the_power_loop_stopped_alone(self):
        """停 Wi-Fi 是電源迴圈的事：它先設旗標再 esp_wifi_stop，先清旗標再 esp_wifi_start；Wi-Fi 事件處理函式在旗標立著時不叫 esp_wifi_connect()。"""
        c = self.code("main/power_main.cpp")
        down = c[c.index("void radio_down()"):c.index("void radio_up()")]
        self.assertLess(down.index("g_wifi_off = true;"), down.index("wifi_pause();"))
        up = c[c.index("void radio_up()"):]
        self.assertLess(up.index("g_wifi_off = false;"), up.index("wifi_resume();"))
        a = self.code("main/app_main.cpp")
        h = a[a.index("void wifi_event("):a.index("bool wifi_up()")]
        d = h[h.index("WIFI_EVENT_STA_DISCONNECTED"):h.index("IP_EVENT_STA_GOT_IP")]
        self.assertLess(d.index("power_main_radio_off()"), d.index("esp_wifi_connect()"))
        self.assertIn("bool power_main_radio_off(void);", self.code("main/power_main.h"))

    def test_the_touch_that_woke_the_board_is_not_swallowed_by_the_board_layer(self):
        self.assertIn("input_after_wake();", self.code("components/metalio_board/board_power.cpp"))
        keys = self.code("components/metalio_board/board_keys.cpp")
        i = keys.index("void input_after_wake() {")
        self.assertIn("touch_after_wake(true);", keys[i:i + 200])                      # 第一件事：觸控 task 立刻追蹤
        self.assertIn("void input_after_wake();", self.code("components/metalio_board/include/board_keys.hpp"))
        self.assertIn("void touch_after_wake(bool user_wake);", self.code("components/metalio_board/include/board_touch.hpp"))

    def test_the_system_layer_uses_the_slider_in_standby_only(self):
        c = (ROOT / "firmware" / "ew_system" / "ew_system.c").read_text(encoding="utf-8")
        i = c.index("case EW_EV_TOUCH:")
        self.assertIn("if (s->standby) {", c[i:i + 400])
        self.assertIn("ew_swipe_feed(&s->p.shell->lock.slider, &s->swipe, e->kind, e->x, e->y)", c[i:i + 600])


if __name__ == "__main__":
    unittest.main()
