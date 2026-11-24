"""Tests of the `brief` example on the simulated Metalio PDA (`bin/weave app test examples/metalio-brief`).

The simulated device is build/fw/edgeweave-sys-host (the firmware's system layer and Lua runtime, a fake clock, a fake network and a fake motor); the platform's helper
`tests/support_sys.py` drives it. `brief` is an ordinary app (`system = false`), so the first use of the network asks the owner.
"""
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from cli import imaging
from tests.support_sys import REFS_CURRENT, SysHost, check_ref

URL = "http://example.org/brief.txt"
ALLOW = (120, 330)                                  # the `允許` button of the question page


def image(h):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        fb = h.fb(str(Path(d) / "x.fb"))
    return imaging.to_image(480, 800, ["white", "black"], fb)


def ink(im, box):
    x, y, w, hh = box
    return sum(1 for v in im.crop((x, y, x + w, y + hh)).convert("L").tobytes() if v < 128)


def started(body="第一則\\n第二則\\n第三則"):
    """A host with the network scripted, the app launched, the first question answered, the app restarted and its list fetched."""
    h = SysHost("--net", "--haptic", kv=True, examples=True)
    h.cmd("start")
    h.cmd("http_set %s 200 %s" % (URL, body))
    h.cmd("launch metalio-brief")
    assert h.info()["fg_id"] == "ask", h.logs
    while h.info()["fg_id"] == "ask":                # one question per class: first the network, then (when the list has something new) notifications
        h.touch(*ALLOW)
    assert h.info()["fg_id"] == "metalio-brief"
    return h


class Brief(unittest.TestCase):
    def test_first_use_of_the_network_asks_and_then_the_list_is_fetched(self):
        h = started()
        self.addCleanup(h.close)
        requests = [e for e in h.events if e["event"] == "http"]
        self.assertEqual([r["url"] for r in requests], [URL])
        im = image(h)
        self.assertGreater(ink(im, (20, 106, 440, 76)), 300)              # the first row
        self.assertGreater(ink(im, (20, 38, 300, 56)), 100)               # the title row is the system's: the app name
        self.assertEqual(h.info()["failures"], 0)
        check_ref(self, im, "brief", REFS_CURRENT)                         # the picture in docs/design/metalio-ui/v0.2.13/ (EW_UPDATE_REFS=1 renews it)

    def test_soft_keys_refresh_and_mark_everything_read(self):
        h = started()
        self.addCleanup(h.close)
        im = image(h)
        self.assertGreater(ink(im, (190, 766, 100, 34)), 20)              # the label of key 2
        self.assertGreater(ink(im, (350, 766, 100, 34)), 20)              # the label of key 3
        n = len([e for e in h.events if e["event"] == "http"])
        h.key("middle")                                                    # 更新
        self.assertEqual(len([e for e in h.events if e["event"] == "http"]), n + 1)
        before = image(h)
        h.key("right")                                                     # 全部已讀
        self.assertNotEqual(image(h).tobytes(), before.tobytes())
        self.assertEqual(h.info()["failures"], 0)

    def test_a_notification_only_for_new_content_and_it_replaces_the_old_one(self):
        h = started()
        self.addCleanup(h.close)
        self.assertEqual(h.info()["notify_unread"], 0)                     # the first fetch ran before the owner allowed notifications: asked, restarted, no fetch due
        h.cmd("http_set %s 200 第一則\\n新的一則" % URL)
        h.key("middle")                                                    # one line is new: one notification
        self.assertEqual(h.info()["notify_unread"], 1)
        h.key("middle")                                                    # the same lines again: nothing new, nothing posted
        self.assertEqual(h.info()["notify_unread"], 1)
        h.cmd("http_set %s 200 第一則\\n又一則" % URL)
        h.key("middle")                                                    # new again: the old notification of the app is replaced, not piled up
        self.assertEqual(h.info()["notify_unread"], 1)
        self.assertEqual(h.info()["failures"], 0)

    def test_done_marks_survive_a_reboot_through_the_store(self):
        h = started()
        self.addCleanup(h.close)
        h.touch(240, 140)                                                  # tap the first row: done
        marked = image(h)
        h.reboot()
        h.cmd("launch metalio-brief")
        self.assertEqual(h.info()["fg_id"], "metalio-brief")
        self.assertEqual(image(h).tobytes(), marked.tobytes())             # the same page: the state was kept (no new fetch needed within 15 minutes)

    def test_the_minute_event_updates_the_age_text_and_the_status_bar(self):
        h = started()
        self.addCleanup(h.close)
        before = image(h)
        h.step(65000)                                                      # the minute boundary passed
        after = image(h)
        self.assertNotEqual(ink(after, (20, 740, 200, 24)), ink(before, (20, 740, 200, 24)))     # `剛剛更新` became `1 分鐘前`

    def test_a_failed_refresh_keeps_the_list(self):
        h = started()
        self.addCleanup(h.close)
        rows = ink(image(h), (20, 106, 440, 300))
        h.cmd("http_set %s err:timeout x" % URL)
        h.key("middle")
        self.assertEqual(ink(image(h), (20, 106, 440, 300)), rows)
        self.assertTrue(any("refresh failed" in line for line in h.logs))

    def test_the_widget_shows_the_unread_count_on_the_home_page(self):
        h = started()
        self.addCleanup(h.close)
        h.cmd("launch home")
        self.assertGreater(ink(image(h), (20, 158, 214, 120)), 200)         # the card is on the home page without the app running


if __name__ == "__main__":
    unittest.main()
