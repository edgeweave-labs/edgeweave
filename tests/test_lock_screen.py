"""The lock screen of the Metalio PDA (PWR-2): the clock is the system's and ticks every minute, the lock screen refreshes partially, and only the slider and the power key work.

Everything here runs on build/fw/edgeweave-sys-host-shots, which is the system layer, the node core and the real lock screen app (firmware/sysapps/standby) of the firmware.
The power loop and the board (light sleep, the wake timer, BUSY) cannot run on a host: the pure rules are in tests/test_metalio_power.py, the wiring is pinned in tests/test_lock_wiring.py.
"""
import re
import unittest

from tests.support_sys import SysHost
from tests.test_sys_home import KNOB, MID, TITLE, ext, image, mask, remote_args

HARD = 1024                       # boards/metalio-e-ink4.toml ghost_hard
TIME_BOX = (28, 62, 424, 130)     # x, y, w, h: where the system draws the 96 px time (lockscreen.c); the date line is above it at y = 36
DATE_Y = 36
SLIDER_OUT = [(100, 100), (240, 400), (440, 740), (30, 700), (240, 600)]          # taps that are not on the slider's knob or track
# 2026-11-24 23:58:30 and 2026-11-24 14:05:00 in UTC+8 (the host's default clock is 14:05:00)
EPOCH_2358 = 1795500300 + (9 * 3600 + 53 * 60 + 30)
ALL_KEYS = ("left", "middle", "right", "vol_up", "vol_down", "side")


def presents(events):
    return [e for e in events if e["event"] == "present"]


def inside(rect, box):
    x, y, w, h = rect
    bx, by, bw, bh = box
    return x >= bx and y >= by and x + w <= bx + bw and y + h <= by + bh


def tick_lines(h):
    return [l for l in h.logs if l.startswith("lock tick ")]


class Host(unittest.TestCase):
    def host(self, **kw):
        return SysHost(shots=True, **kw)

    def locked(self, h):
        h.cmd("start")
        h.step(5000)
        h.cmd("lock_request")
        self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))


class MinuteTick(Host):
    """T0: the system layer redraws only the time, in C, without running the lock screen app."""

    def test_a_tick_is_one_partial_refresh_of_the_time_glyph_box_and_runs_no_lua(self):
        with self.host() as h:
            self.locked(h)
            before = h.info()
            got = presents(h.step(60000))                          # 14:05:05 -> 14:06:05: one minute boundary
            self.assertEqual(len(got), 1, got)
            self.assertEqual((got[0]["partial"], got[0]["fast"]), (1, 0))
            self.assertTrue(inside(got[0]["rect"], TIME_BOX), got[0]["rect"])
            self.assertGreater(got[0]["rect"][1], DATE_Y + 16)     # the date line did not change: it is not touched
            after = h.info()
            self.assertEqual(after["launches"], before["launches"])    # no app was started: the lock screen app did not run
            self.assertEqual(after["lock_ticks"], before["lock_ticks"] + 1)
            self.assertEqual((after["fg_id"], after["standby"]), ("standby", 1))

    def test_the_tick_shows_the_new_minute_and_nothing_else_moved(self):
        with self.host() as h:
            self.locked(h)
            first = image(h)
            h.step(60000)
            second = image(h)
            diff = [(x, y) for y in range(second.height) for x in range(second.width) if first.getpixel((x, y)) != second.getpixel((x, y))]
            self.assertTrue(diff)
            xs, ys = [p[0] for p in diff], [p[1] for p in diff]
            self.assertTrue(inside((min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1), TIME_BOX))

    def test_every_tick_logs_one_line_with_the_area_and_the_mode(self):
        with self.host() as h:
            self.locked(h)
            h.step(60000)
            h.step(60000)
            lines = tick_lines(h)
            self.assertEqual(len(lines), 2, lines)
            for line, minute in zip(lines, ("14:06", "14:07")):
                m = re.fullmatch(r"lock tick (\d+:\d\d) redraw=(\d+),(\d+),(\d+),(\d+) area=(\d+)% mode=(\w+) why=(\w+) debt=(\d+) ms=(\d+)", line)
                self.assertIsNotNone(m, line)
                self.assertEqual((m.group(1), m.group(7), m.group(8)), (minute, "partial", "partial"))
                self.assertLess(int(m.group(6)), 5)                # a few percent of the screen at most

    def test_the_date_line_is_redrawn_only_when_the_date_changes(self):
        with self.host() as h:
            h.cmd("clock %d" % EPOCH_2358)
            self.locked(h)
            below = presents(h.step(60000))                         # 23:59: the date is the same
            self.assertEqual(len(below), 1)
            self.assertGreater(below[0]["rect"][1], DATE_Y + 16, below[0]["rect"])
            across = presents(h.step(60000))                        # 00:00 on the 25th: the date line changes too
            self.assertEqual(len(across), 1)
            self.assertLessEqual(across[0]["rect"][1], DATE_Y + 8, across[0]["rect"])
            self.assertEqual(across[0]["partial"], 1)
            after = presents(h.step(60000))                         # 00:01: back to the time only
            self.assertGreater(after[0]["rect"][1], DATE_Y + 16, after[0]["rect"])

    def test_no_time_that_can_be_trusted_means_no_clock_block_and_no_tick(self):
        with self.host() as h:
            h.cmd("clock none")
            self.locked(h)
            before = h.info()
            self.assertEqual(presents(h.step(120000)), [])
            self.assertEqual(h.info()["lock_ticks"], before["lock_ticks"])

    def test_the_system_is_busy_from_the_wake_until_the_tick_is_drawn(self):
        """The power loop reads `busy` before it sleeps again: the wake posts work, the ui task's next step answers it."""
        with self.host() as h:
            self.locked(h)
            self.assertEqual(h.info()["busy"], 0)
            h.cmd("post_timer_wake")
            self.assertEqual(h.info()["busy"], 1)
            h.step(0)
            self.assertEqual(h.info()["busy"], 0)

    def test_a_minute_tick_while_unlocked_does_not_use_the_lock_path(self):
        with self.host() as h:
            h.cmd("start")
            h.step(5000)
            h.step(60000)
            self.assertEqual(h.info()["lock_ticks"], 0)
            self.assertEqual(tick_lines(h), [])

    def test_the_standby_app_does_not_draw_the_time_and_has_no_timer_of_its_own(self):
        from tests.support import ROOT
        lua = (ROOT / "firmware" / "sysapps" / "standby" / "main.lua").read_text(encoding="utf-8")
        code = "\n".join(l.split("--")[0] for l in lua.splitlines())
        self.assertNotIn("weave.every", code)
        self.assertNotIn("clock_text", code)
        self.assertNotIn("date_text", code)
        self.assertNotIn(", 96)", code)

    def test_an_hour_of_ticks_washes_only_by_debt_and_never_rides_along(self):
        """Hourly ghost cleaning is not a schedule: it is the debt of the tiles the time touches. Sixty ticks on the same glyph box; a full refresh only when the debt reached the hard limit."""
        with self.host() as h:
            self.locked(h)
            fulls, partials, worst = [], 0, 0
            for _ in range(60):
                for p in presents(h.step(60000)):
                    if p["partial"]:
                        partials += 1
                    else:
                        fulls.append(p)
            lines = tick_lines(h)
            self.assertEqual(len(lines), 60)
            for line in lines:
                m = re.search(r"mode=(\w+) why=(\w+) debt=(\d+)", line)
                if m.group(1) == "partial":
                    self.assertEqual(m.group(2), "partial", line)
                else:
                    self.assertEqual((m.group(1), m.group(2)), ("full_fast", "debt"), line)       # not piggyback, not anything else
                    self.assertGreaterEqual(int(m.group(3)), HARD, line)
            self.assertEqual(len(fulls) + partials, 60)
            self.assertGreater(partials, 40)                        # most of the hour is partial
            print("\nan hour of minute ticks: %d partial, %d full (debt)" % (partials, len(fulls)))


class LockRefreshIsAmbient(Host):
    """Entering standby, the tick and unlocking all use partial refresh; only the debt of the touched tiles forces a full one."""

    def debt(self, h):
        """Panel switches on the home page leave debt on the same area (the same sequence as tests/test_epd_system_wiring.py)."""
        h.cmd("start")
        h.step(5000)
        for name in ("notify", "home", "apps"):
            h.touch(*TITLE[name])
        self.assertGreaterEqual(h.info()["ghost_max"], 512)         # at the low threshold: a normal large update would ride along now

    def test_entering_standby_with_debt_is_partial_not_a_ride_along_full_refresh(self):
        with self.host() as h:
            self.debt(h)
            got = presents(h.cmd("lock_request"))
            self.assertEqual([(p["partial"], p["fast"]) for p in got], [(1, 0)], got)
            self.assertGreaterEqual(h.info()["ghost_max"], 512)     # nothing was washed

    def test_unlocking_back_to_the_previous_page_with_debt_is_partial_too(self):
        with self.host() as h:
            self.debt(h)
            h.cmd("lock_request")
            got = self.slide(h)
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("home", 0))
            self.assertEqual([(p["partial"], p["fast"]) for p in got], [(1, 0)], got)

    def slide(self, h):
        """The presents of the whole drag (the unlock happens on the move that crosses the threshold)."""
        got = presents(h.touch(KNOB, MID, "down"))
        for i in range(1, 6):
            got += presents(h.touch(KNOB + (370 - KNOB) * i // 5, MID, "move"))
        return got + presents(h.touch(370, MID, "up"))

    def test_the_ambient_hint_belongs_to_the_lock_only_the_next_large_update_rides_along_again(self):
        with self.host() as h:
            self.debt(h)
            h.cmd("lock_request")
            self.slide(h)
            got = presents(h.touch(*TITLE["notify"]))               # a panel switch the user made: normal rules, the wash rides along
            self.assertEqual([(p["partial"], p["fast"]) for p in got], [(0, 1)], got)
            self.assertEqual(h.info()["ghost_max"], 0)

    def test_a_full_refresh_happens_when_the_touched_tiles_reached_the_hard_limit(self):
        with self.host() as h:
            h.cmd("clock %d" % EPOCH_2358)
            self.locked(h)
            seen = []
            for _ in range(60):
                seen += presents(h.step(60000))
            self.assertTrue([p for p in seen if not p["partial"]], "debt on the time glyphs must reach the hard limit within an hour")
            for line in tick_lines(h):
                m = re.search(r"mode=(\w+) why=(\w+) debt=(\d+)", line)
                if m.group(1) != "partial":
                    self.assertEqual(m.group(2), "debt")


class SyncRedraw(Host):
    """The widgets of the lock screen are redrawn only after a sync window; a tick never touches them."""

    def publish(self, h, text):
        return ext(h, "publish", remote_args("home-status", "status", "wide", [mask("status", 16, 14, 10), mask(text, 28, 14, 36)], 110))

    def test_a_widget_that_changed_while_locked_is_drawn_after_the_sync_window_and_not_by_a_tick(self):
        with self.host() as h:
            h.cmd("start")
            self.publish(h, "A 23.5")
            h.cmd("launch home")
            h.step(5000)
            h.cmd("lock_request")
            start = h.info()["launches"]
            self.publish(h, "B 24.0")                               # the Hub pushed a new snapshot during the sync window
            self.assertEqual(presents(h.step(0)), [])                # nothing is drawn by the snapshot itself
            ticked = presents(h.step(60000))                        # the tick draws only the time
            self.assertTrue(all(inside(p["rect"], TIME_BOX) for p in ticked), ticked)
            self.assertEqual(h.info()["launches"], start)
            got = presents(h.cmd("lock_redraw"))                    # the sync window ended
            self.assertEqual(h.info()["launches"], start + 1)       # the lock screen app ran once
            self.assertEqual(len(got), 1, got)
            self.assertEqual(got[0]["partial"], 1)
            self.assertFalse(inside(got[0]["rect"], TIME_BOX), got[0]["rect"])        # the widget area changed, not the time

    def test_a_redraw_after_a_sync_window_that_brought_nothing_costs_no_refresh(self):
        with self.host() as h:
            h.cmd("start")
            self.publish(h, "A 23.5")
            h.cmd("launch home")
            h.step(5000)
            h.cmd("lock_request")
            self.assertEqual(presents(h.cmd("lock_redraw")), [])
            self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))


class OneOwnerOfEachThing(unittest.TestCase):
    """What was replaced is gone, and each thing has one owner (the firmware wiring cannot run on a host: pinned in the source)."""

    def src(self, rel):
        from tests.support import ROOT
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_the_standby_sleep_wakes_only_on_the_power_key_and_the_slider(self):
        c = self.src("firmware/idf/metalio/main/power_main.cpp")
        self.assertIn("board::light_sleep(ML_WAKE_POWER | ML_WAKE_TOUCH, timer_ms, &by, &slept_ms)", c)
        self.assertNotIn("ML_WAKE_EXP", c)
        self.assertNotIn("ML_WAKE_SIDE", c)

    def test_the_old_any_key_unlock_path_is_gone(self):
        for rel in ("firmware/idf/metalio/main/power_main.cpp", "firmware/idf/metalio/components/metalio_board/metalio_logic.c",
                    "firmware/idf/metalio/components/metalio_board/metalio_logic.h"):
            self.assertNotIn("ml_wake_is_key", self.src(rel), rel)
        for rel in ("firmware/ew_system/ew_system.c", "firmware/ew_system/ew_sys_priv.h"):
            self.assertNotIn("swallow_key", self.src(rel), rel)

    def test_the_lock_rule_for_keys_is_in_one_place_before_the_queue(self):
        c = self.src("firmware/ew_system/ew_system.c")
        body = c[c.index("void ew_system_post_key("):c.index("void ew_system_post_touch(")]
        self.assertLess(body.index("if (locked(s))"), body.index("ew_push_event"))
        self.assertLess(body.index("if (locked(s))"), body.index("++s->home_posted"))          # the HOME abort is behind the gate too
        self.assertEqual(c.count("static int locked(ew_system *s)"), 1)

    def test_the_clock_block_and_the_hint_have_one_owner_each(self):
        lock = self.src("firmware/ew_system/lockscreen.c")
        self.assertIn("void ew_lock_build(", lock)
        self.assertIn("int ew_lock_wants_ambient(", lock)
        for rel in ("firmware/ew_system/chrome.c", "firmware/ew_system/apphost.c", "firmware/ew_system/prov_app.c", "firmware/ew_system/fgapp.c"):
            t = self.src(rel)
            self.assertNotIn('"ambient"', t, rel)                       # only scene_compose.c writes the hint, and only lockscreen.c decides it
        comp = self.src("firmware/ew_system/scene_compose.c")
        self.assertEqual(comp.count('"ambient"'), 1)
        node = self.src("firmware/node_core/node_refresh.c")
        self.assertIn("NODE_REFRESH_AMBIENT", node)
        for name in ("standby", "lock", "home"):                          # no special case keyed on an app in the refresh code
            self.assertNotIn('"%s"' % name, node)

    def test_the_policy_has_no_redraw_floor_and_no_fixed_ten_minute_timer(self):
        h = self.src("firmware/ew_system/power_policy.h")
        for gone in ("EW_POWER_REDRAW_MS", "EW_POWER_SLEEP_TIMER_S", "timer_s"):
            self.assertNotIn(gone, h, gone)

    def test_the_t0_tick_count_comes_from_the_system_layer(self):
        c = self.src("firmware/idf/metalio/main/power_main.cpp")
        self.assertIn("out->ticks = system_lock_ticks();", c)
        self.assertNotIn("out->ticks = 0;", c)
        self.assertIn("ticks=%u", c)                                                                    # the stats line carries it next to the T0 time


if __name__ == "__main__":
    unittest.main()
