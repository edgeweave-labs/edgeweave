"""The app-facing OS API of the device (docs/reference/app-api.md), exercised on the simulated device (build/fw/edgeweave-sys-host: the same system layer, runtime and apps as the firmware).

One class per area: the system-drawn chrome (status bar, title row, rect), app lifecycle and the minute event, network (net.status, net.http, permissions), weave.store, notifications and haptic.
The test apps are in tests/sysapps/t_*."""
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from cli import imaging
from tests.support_sys import REFS_CURRENT, SysHost, check_ref

PALETTE = ["white", "black"]
BELL = (354, 18)


def image(h):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        fb = h.fb(str(Path(d) / "x.fb"))
    return imaging.to_image(480, 800, PALETTE, fb)


def ink(im, box):
    x, y, w, hh = box
    return sum(1 for v in im.crop((x, y, x + w, y + hh)).convert("L").tobytes() if v < 128)


def lines(h, prefix):
    return [line.split("app ", 1)[-1].split(": ", 1)[-1] for line in h.logs if ": " + prefix in line]


class Chrome(unittest.TestCase):
    def test_full_mode_gives_a_rect_below_the_status_bar_and_title_row(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_chrome")
            self.assertEqual(lines(h, "chrome")[-1], "chrome mode=full rect=0,98,480,702 title=外框測試 back=false")
            im = image(h)
            self.assertGreater(ink(im, (0, 36, 480, 2)), 400)               # the rule of the status bar
            self.assertGreater(ink(im, (20, 40, 300, 50)), 100)             # the title (the app name)
            self.assertEqual(ink(im, (100, 0, 150, 20)), 0)                 # what the app drew into the status bar is wiped
            self.assertGreater(ink(im, (0, 0, 120, 36)), 20)                # the clock
            check_ref(self, im, "chrome-full", REFS_CURRENT)

    def test_bare_and_fullscreen_modes_change_the_rect(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_chrome")
            h.touch(240, 400)
            self.assertEqual(lines(h, "chrome")[-1], "chrome mode=bare rect=0,38,480,762 title=外框測試 back=false")
            im = image(h)
            self.assertEqual(ink(im, (20, 96, 440, 2)), 0)                  # no title row (and no rule under it) in bare mode
            check_ref(self, im, "chrome-bare", REFS_CURRENT)
            h.touch(240, 400)
            self.assertEqual(lines(h, "chrome")[-1], "chrome mode=fullscreen rect=0,0,480,800 title=外框測試 back=false")
            im = image(h)
            self.assertGreater(ink(im, (100, 0, 150, 20)), 1000)            # fullscreen: the app owns every pixel, the black bar it drew shows

    def test_back_arrow_and_title_are_set_by_the_app_and_a_tap_on_the_arrow_reaches_it(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_chrome")
            h.touch(240, 600)
            self.assertIn("title=第二頁 back=true", lines(h, "chrome")[-1])
            h.touch(30, 60)
            self.assertIn("back title=第二頁", lines(h, "back")[-1])
            self.assertEqual(h.info()["fg_id"], "t_chrome")

    def test_the_bell_goes_to_the_app_when_it_subscribed_otherwise_to_the_notification_panel(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("notify info 你好")
            h.cmd("launch t_chrome")
            h.touch(*BELL)
            self.assertEqual(lines(h, "bell")[-1], "bell unread=1")
            self.assertEqual(h.info()["fg_id"], "t_chrome")
            h.cmd("launch t_hello")                                          # fullscreen test app: the status bar is not drawn and no bell
            h.touch(*BELL)
            self.assertEqual(h.info()["fg_id"], "t_hello")

    def test_a_tap_in_the_status_bar_never_reaches_the_app(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_chrome")
            before = len(lines(h, "chrome"))
            h.touch(240, 20)
            h.touch(100, 70)                                                 # the title row
            self.assertEqual(len(lines(h, "chrome")), before)

    def test_gear_in_the_title_row_opens_the_apps_settings(self):
        with SysHost(kv=True) as h:
            h.cmd("start")
            h.cmd("launch t_gear")
            im = image(h)
            self.assertGreater(ink(im, (430, 50, 30, 30)), 60)               # the gear
            h.touch(445, 66)
            self.assertEqual(h.info()["fg_id"], "settings")

    def test_status_bar_redraws_every_minute_and_only_when_something_changed(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_gear")
            n = h.info()["presents"]
            h.step(30000)
            self.assertEqual(h.info()["presents"], n)                        # nothing changed: no refresh
            h.step(40000)                                                    # the minute boundary passed
            self.assertGreater(h.info()["presents"], n)
            n = h.info()["presents"]
            h.cmd("notify info 新通知")                                      # the unread count is part of the bar
            h.step(61000)
            self.assertGreater(h.info()["presents"], n)

    def test_softkey_strip_is_part_of_the_same_rect(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_softkeys")
            self.assertTrue(any("usable true 764" in line for line in h.logs))


class Lifecycle(unittest.TestCase):
    def test_foreground_background_and_the_app_info(self):
        with SysHost(kv=True) as h:
            h.cmd("start")
            h.cmd("launch t_life")
            self.assertEqual(lines(h, "info")[-1], "info id=t_life system=true chrome=fullscreen min=300 max=3600")
            self.assertEqual(lines(h, "foreground")[-1], "foreground launch runs=nil")
            h.key("left")                                                     # home
            self.assertEqual(lines(h, "background")[-1], "background home")
            self.assertEqual(lines(h, "after background"), [])                # calls made in the background turn are not executed
            self.assertEqual(h.info()["failures"], 0)
            h.cmd("launch t_life")
            self.assertEqual(lines(h, "foreground")[-1], "foreground launch runs=1")      # the state saved in background survived

    def test_background_reason_for_switching_and_locking(self):
        with SysHost(kv=True) as h:
            h.cmd("start")
            h.cmd("launch t_life")
            h.cmd("launch t_hello")
            self.assertEqual(lines(h, "background")[-1], "background switch")
            h.cmd("launch t_life")
            h.cmd("lock_request")
            self.assertEqual(lines(h, "background")[-1], "background lock")
            h.cmd("power_click")
            self.assertEqual(lines(h, "foreground")[-1].split(" runs")[0], "foreground unlock")

    def test_minute_event_is_aligned_and_not_sent_at_launch(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_life")
            self.assertEqual(lines(h, "minute"), [])
            h.step(30000)
            self.assertEqual(lines(h, "minute"), [])
            h.step(40000)
            self.assertEqual(lines(h, "minute"), ["minute 14:06"])
            h.step(60000)
            self.assertEqual(lines(h, "minute")[-1], "minute 14:07")
            self.assertEqual(len(lines(h, "minute")), 2)

    def test_no_minute_event_when_the_clock_is_not_set(self):
        with SysHost() as h:
            h.cmd("start")
            h.clock(None)
            h.cmd("launch t_life")
            h.step(120000)
            self.assertEqual(lines(h, "minute"), [])

    def test_keep_awake_has_a_cap_and_ends_with_the_app(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_life")
            h.touch(100, 100)
            self.assertEqual(lines(h, "keep_awake")[-1], "keep_awake true 300")
            self.assertEqual(h.info()["keep_awake"], 1)
            h.step(301000)
            self.assertEqual(h.info()["keep_awake"], 0)                       # expired by itself
            h.touch(100, 100)                                                 # the app toggles: this tap cancels
            self.assertEqual(h.info()["keep_awake"], 0)
            h.touch(100, 100)
            self.assertEqual(h.info()["keep_awake"], 1)
            h.touch(100, 500)                                                 # asks for far more than the cap
            self.assertEqual(lines(h, "keep_awake")[-1], "keep_awake true 600")
            h.key("left")
            self.assertEqual(h.info()["keep_awake"], 0)                       # leaving the foreground cancels it

    def test_refresh_declaration_is_accepted_and_reported_back(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_life")
            self.assertIn("min=300 max=3600", lines(h, "info")[-1])


class Network(unittest.TestCase):
    def setUp(self):
        self.h = SysHost("--net")
        self.addCleanup(self.h.close)
        self.h.cmd("start")
        self.h.cmd("http_set http://sim.test/hello 200 hi there")
        self.h.cmd("http_set http://sim.test/post 201 created-long")
        self.h.cmd("launch t_net")

    def test_status_and_changed_event(self):
        h = self.h
        self.assertEqual(lines(h, "net link")[-1], "net link=wifi online=true hub=false last_sync=0")
        h.cmd("link none")
        h.cmd("link cellular")
        self.assertEqual([x for x in lines(h, "changed")], ["changed none", "changed cellular"])

    def test_get_returns_status_body_and_limited_headers(self):
        h = self.h
        h.touch(240, 100)
        got = lines(h, "get ok")[-1]
        self.assertIn("get ok=true status=200 body=hi there", got)
        ev = [e for e in h.events if e["event"] == "http"][-1]
        self.assertEqual((ev["method"], ev["url"], ev["timeout_ms"], ev["max_bytes"]), ("GET", "http://sim.test/hello", 5000, 1024))

    def test_request_passes_headers_body_timeout_and_truncates_the_answer(self):
        h = self.h
        h.touch(240, 300)
        got = lines(h, "post ok")[-1]
        self.assertIn("post ok=true status=201 body=crea", got)
        self.assertIn("trunc=true", got)
        ev = [e for e in h.events if e["event"] == "http"][-1]
        self.assertEqual((ev["method"], ev["headers"], ev["body_len"], ev["timeout_ms"], ev["max_bytes"]), ("POST", "X-Test: 1", 7, 7000, 4))

    def test_bad_arguments_and_provider_errors_have_a_code(self):
        h = self.h
        h.touch(100, 600)
        self.assertIn("bad ok=false", lines(h, "bad ok")[-1])
        self.assertIn("err=bad_args: method", lines(h, "bad ok")[-1])
        self.assertIn("err=bad_args: url must start with http", lines(h, "badurl ok")[-1])
        self.assertIn("err=dns:", lines(h, "nohost ok")[-1])
        self.assertEqual(h.info()["failures"], 0)

    def test_requests_queue_and_every_answer_arrives_in_order(self):
        h = self.h
        h.touch(400, 600)
        self.assertEqual(lines(h, "burst"), ["burst 1 200", "burst 2 200", "burst 3 200"])
        self.assertEqual(sum(1 for e in h.events if e["event"] == "http"), 3)

    def test_no_provider_means_no_capability(self):
        with SysHost() as h:                                                  # no --net
            h.cmd("start")
            h.cmd("launch t_net")
            self.assertEqual(h.info()["fg_id"], "home")                       # needs net.http, which this platform does not have: the launch is refused
            self.assertTrue(any("net.http" in line for line in h.logs))

    def test_sync_done_event_and_last_sync(self):
        with SysHost("--net") as h:
            h.cmd("start")
            h.cmd("launch t_life")
            h.cmd("sync_done 3 1")
            self.assertEqual(lines(h, "synced")[-1], "synced requests=3 failed=1")
            h.cmd("launch t_net")
            self.assertNotIn("last_sync=0", lines(h, "net link")[-1])


class Permissions(unittest.TestCase):
    def test_first_use_asks_then_follows_the_answer(self):
        with SysHost("--net", kv=True) as h:
            h.cmd("start")
            h.cmd("http_set http://sim.test/ 200 ok")
            h.cmd("launch t_perm")
            h.touch(100, 100)
            self.assertIn("perm http ok=false", lines(h, "perm http")[-1])
            self.assertIn("err=ask:", lines(h, "perm http")[-1])
            self.assertEqual(h.info()["fg_id"], "ask")                        # the system opened the question
            im = image(h)
            self.assertGreater(ink(im, (20, 140, 440, 80)), 200)              # the app name and what it wants
            check_ref(self, im, "ask", REFS_CURRENT)
            h.touch(120, 330)                                                  # 允許
            self.assertEqual(h.info()["fg_id"], "t_perm")                     # the app is restarted
            h.touch(100, 100)
            self.assertIn("perm http ok=true status=200", lines(h, "perm http")[-1])

    def test_not_allowed_is_remembered(self):
        with SysHost("--net", kv=True) as h:
            h.cmd("start")
            h.cmd("http_set http://sim.test/ 200 ok")
            h.cmd("launch t_perm")
            h.touch(100, 100)
            h.touch(360, 330)                                                  # 不允許
            h.touch(100, 100)
            self.assertIn("err=denied:", lines(h, "perm http")[-1])
            h.reboot()
            h.cmd("launch t_perm")
            h.touch(100, 100)
            self.assertIn("err=denied:", lines(h, "perm http")[-1])           # stored, not only in memory
            self.assertEqual(h.info()["fg_id"], "t_perm")

    def test_notifications_follow_the_same_rule(self):
        with SysHost("--net", kv=True) as h:
            h.cmd("start")
            h.cmd("launch t_perm")
            h.touch(100, 300)
            self.assertIn("err=denied: update", lines(h, "perm update")[-1])           # the system's own kind is refused whatever the permission
            h.touch(100, 600)
            self.assertIn("err=ask:", lines(h, "perm notify")[-1])
            self.assertEqual(h.info()["fg_id"], "ask")

    def test_system_apps_are_always_allowed(self):
        with SysHost("--net") as h:
            h.cmd("start")
            h.cmd("http_set http://sim.test/ 200 ok")
            h.cmd("launch t_net")
            h.touch(240, 100)
            self.assertIn("get ok=true", lines(h, "get ok")[-1])


class Store(unittest.TestCase):
    def test_store_survives_a_reboot_and_goes_with_the_app(self):
        with SysHost(kv=True) as h:
            h.cmd("start")
            h.cmd("launch t_store")
            self.assertIn("store n=1 limit=16384 title=筆記", lines(h, "store n")[-1])
            h.reboot()
            h.cmd("launch t_store")
            self.assertIn("store n=2", lines(h, "store n")[-1])
            h.cmd("app_removed t_store")
            h.cmd("start")
            h.cmd("launch t_store")
            self.assertIn("store n=1", lines(h, "store n")[-1])

    def test_store_has_a_size_cap_and_set_says_so(self):
        with SysHost(kv=True) as h:
            h.cmd("start")
            h.cmd("launch t_store")
            h.touch(100, 100)
            self.assertEqual(lines(h, "big1")[-1], "big1 true nil")
            self.assertIn("big2 false store_full", lines(h, "big2")[-1])
            h.touch(100, 600)
            self.assertIn("deleted big, used=", lines(h, "deleted")[-1])
            h.reboot()
            h.cmd("launch t_store")
            h.touch(100, 100)
            self.assertEqual(lines(h, "big1")[-1], "big1 true nil")

    def test_one_turn_writes_the_store_once(self):
        with SysHost(kv=True) as h:
            h.cmd("start")
            before = h.info()["kv_sets"]
            h.cmd("launch t_store")                                           # two sets in the first turn
            self.assertEqual(h.info()["kv_sets"] - before, 1)


class NotifyAndHaptic(unittest.TestCase):
    def test_an_app_posts_and_clears_only_its_own_notifications(self):
        with SysHost("--haptic") as h:
            h.cmd("start")
            h.cmd("notify info 系統的")
            h.cmd("launch t_notify")
            self.assertEqual(lines(h, "haptic")[-1], "haptic present")
            h.touch(240, 100)
            self.assertEqual(lines(h, "post info")[-1], "post info ok=true id=2 err=nil")
            h.touch(240, 300)
            self.assertEqual(lines(h, "post decide")[-1], "post decide ok=true id=3")
            self.assertEqual(lines(h, "post update")[-1], "post update ok=true err=nil")        # a system app may post the system's own kind
            self.assertEqual(h.info()["notify_unread"], 4)
            h.touch(100, 600)
            self.assertEqual(lines(h, "clear")[-1], "clear removed=3")
            self.assertEqual(h.info()["notify_unread"], 1)                    # the system's own notice stays

    def test_only_decide_vibrates(self):
        with SysHost("--haptic") as h:
            h.cmd("start")
            h.cmd("launch t_notify")
            h.touch(240, 100)
            self.assertEqual([e for e in h.events if e["event"] == "haptic"], [])
            h.touch(240, 300)
            self.assertEqual([e["ms"] for e in h.events if e["event"] == "haptic"], [35])

    def test_haptic_pulse_and_its_absence(self):
        with SysHost("--haptic") as h:
            h.cmd("start")
            h.cmd("launch t_notify")
            h.touch(400, 600)
            self.assertEqual(lines(h, "play ok")[-1], "play ok=true")
            self.assertIn("play0 ok=false err=bad_args", lines(h, "play0")[-1])
            self.assertEqual([e["ms"] for e in h.events if e["event"] == "haptic"], [60])
        with SysHost() as h:                                                  # a board without a motor
            h.cmd("start")
            h.cmd("launch t_notify")
            self.assertEqual(lines(h, "haptic")[-1], "haptic absent")
            self.assertEqual(h.info()["failures"], 0)

    def test_unknown_methods_are_not_supported_and_never_crash(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_unsupported")
            self.assertEqual(h.info()["failures"], 0)


if __name__ == "__main__":
    unittest.main()
