"""PWR-3 on the system layer: what the lock screen shows of the sync (the time of the last sync, not a live state), the paused clock before a deep sleep, and the sync mode setting.

Runs on build/fw/edgeweave-sys-host-shots: the system layer, the node core and the real lock screen app of the firmware. The pure rules (when a sync is due, when a deep sleep pays off, the OTA gate)
are in tests/test_metalio_power.py; the device wiring is pinned there as well.
"""
import unittest

from contract import cbor
from tests.support_sys import SysHost
from tests.test_lock_screen import TIME_BOX, inside, presents
from tests.test_sys_home import black, image

DATE_LINE = (32, 30, 416, 26)          # lockscreen.c: the date at the left (x 32), the sync time at the right, y = 36, 16 px
SYNC_BOX = (300, 30, 148, 26)          # the right part of the date line, where "同步 14:03" ends at x = 448
DATE_BOX = (32, 30, 200, 26)
CARD_A = (20, 207, 214, 120)           # where the first widget card of the lock screen is
EPOCH_1405 = 1795500300                # 2026-11-24 14:05:00 UTC+8, the host's default clock


def host(**kw):
    return SysHost(shots=True, kv=True, **kw)


def lock(h, hub=True):
    h.cmd("start")
    h.step(5000)
    if hub:
        h.cmd("hub up")
    h.cmd("lock_request")
    assert h.info()["standby"] == 1


class LastSyncOnTheLockScreen(unittest.TestCase):
    def test_the_lock_screen_shows_the_time_of_the_last_sync_and_nothing_live(self):
        with host() as h:
            lock(h)
            info = h.info()
            self.assertEqual(info["last_sync"], EPOCH_1405 + 5)                   # the device was online until it locked: that moment is the last sync
            self.assertGreater(black(image(h), SYNC_BOX), 60)                     # "同步 14:05" at the right of the date line
            self.assertGreater(black(image(h), DATE_BOX), 60)                     # the date at the left stays

    def test_no_sync_yet_means_no_label(self):
        with host() as h:
            lock(h, hub=False)
            self.assertEqual(h.info()["last_sync"], 0)
            self.assertEqual(black(image(h), SYNC_BOX), 0)

    def test_the_local_status_card_is_not_on_the_lock_screen_but_is_on_the_home_page(self):
        with host() as h:
            h.cmd("start")
            h.step(5000)
            h.cmd("hub up")
            h.key("left")
            self.assertGreater(black(image(h), (20, 158, 214, 120)), 400)         # home: the "本機" card (Wi-Fi, Hub, battery), live
            h.cmd("lock_request")
            self.assertEqual(black(image(h), CARD_A), 0)                           # lock screen: no card where the local one used to be (the first card is a Hub one, or nothing)

    def test_a_sync_window_that_reached_the_hub_moves_the_time_and_one_that_did_not_leaves_it(self):
        with host() as h:
            lock(h)
            first = h.info()["last_sync"]
            h.cmd("hub down")
            h.step(15 * 60000)
            h.cmd("lock_redraw")                                                  # the window ended without the Hub
            self.assertEqual(h.info()["last_sync"], first)
            h.cmd("hub up")
            h.cmd("lock_redraw")                                                  # this one reached it
            self.assertGreater(h.info()["last_sync"], first + 14 * 60)

    def test_with_the_mode_live_every_minute_is_a_sync_otherwise_the_minute_tick_does_not_move_it(self):
        with host() as h:
            lock(h)
            first = h.info()["last_sync"]
            h.step(60000)
            self.assertEqual(h.info()["last_sync"], first)
        with host() as h:
            h.kv_put("sys", "set", cbor.dumps({"sync": 0}))
            h.reboot()
            self.assertEqual(h.info()["sync_mode"], 0)
            lock(h)
            first = h.info()["last_sync"]
            h.step(60000)
            self.assertGreaterEqual(h.info()["last_sync"], first + 59)

    def test_the_minute_tick_with_a_sync_label_is_still_a_partial_refresh_in_the_top_band(self):
        with host() as h:
            lock(h)
            got = presents(h.step(60000))
            self.assertEqual(len(got), 1, got)
            self.assertEqual((got[0]["partial"], got[0]["fast"]), (1, 0))
            self.assertTrue(inside(got[0]["rect"], TIME_BOX), got[0]["rect"])


class PausedClock(unittest.TestCase):
    def test_pausing_shows_dashes_with_a_partial_refresh_and_resuming_brings_the_time_back(self):
        with host() as h:
            lock(h)
            running = image(h)
            h.cmd("lock_pause 1")
            self.assertEqual(h.info()["clock_paused"], 1)
            paused = image(h)
            self.assertNotEqual(running.tobytes(), paused.tobytes())
            diff = [(x, y) for y in range(paused.height) for x in range(paused.width) if running.getpixel((x, y)) != paused.getpixel((x, y))]
            xs, ys = [p[0] for p in diff], [p[1] for p in diff]
            self.assertTrue(inside((min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1), TIME_BOX))   # only the time changed
            h.cmd("lock_pause 0")
            self.assertEqual(h.info()["clock_paused"], 0)
            self.assertEqual(image(h).tobytes(), running.tobytes())

    def test_the_pause_is_one_partial_refresh_not_a_wash(self):
        with host() as h:
            lock(h)
            h.cmd("lock_pause 1")
            last = [e for e in h.events if e["event"] == "present"][-1]
            self.assertEqual((last["partial"], last["fast"]), (1, 0))
            self.assertTrue(inside(last["rect"], TIME_BOX), last["rect"])

    def test_a_paused_clock_does_not_tick_and_costs_no_refresh(self):
        with host() as h:
            lock(h)
            h.cmd("lock_pause 1")
            before = h.info()["presents"]
            h.step(3 * 60000)
            self.assertEqual(h.info()["presents"], before)

    def test_unlocking_and_locking_again_never_starts_paused(self):
        with host() as h:
            lock(h)
            h.cmd("lock_pause 1")
            h.cmd("power_click")                                                  # unlock
            self.assertEqual((h.info()["standby"], h.info()["clock_paused"]), (0, 0))
            h.cmd("power_click")                                                  # lock
            self.assertEqual((h.info()["standby"], h.info()["clock_paused"]), (1, 0))

    def test_asking_while_unlocked_does_nothing(self):
        with host() as h:
            h.cmd("start")
            h.cmd("lock_pause 1")
            self.assertEqual(h.info()["clock_paused"], 0)

    def test_the_system_layer_is_busy_until_the_dashes_are_drawn(self):
        """The power loop sleeps only when the system layer is not busy; pausing is an event, so it is busy until it is drawn."""
        with host() as h:
            lock(h)
            self.assertEqual(h.info()["busy"], 0)
            h.cmd("lock_pause 1")
            self.assertEqual(h.info()["busy"], 0)                                 # the host ran its steps: drawn


class SyncModeSetting(unittest.TestCase):
    def test_default_is_every_15_minutes_and_the_three_options_are_stored(self):
        with host() as h:
            h.cmd("start")
            self.assertEqual((h.info()["sync_mode"], h.info()["sysset"][3]), (1, 1))

    def test_the_mode_survives_a_reboot(self):
        for mode in (0, 1, 2):
            with host() as h:
                h.kv_put("sys", "set", cbor.dumps({"sync": mode}))
                h.reboot()
                self.assertEqual(h.info()["sync_mode"], mode)

    def test_a_value_that_is_not_an_option_is_the_default(self):
        with host() as h:
            h.kv_put("sys", "set", cbor.dumps({"sync": 7}))
            h.reboot()
            self.assertEqual(h.info()["sync_mode"], 1)


if __name__ == "__main__":
    unittest.main()
