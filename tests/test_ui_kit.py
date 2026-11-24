"""The UI kit `weave.ui` (runtime/lua/ui.lua): the parts every app is made of, run on the simulated device with the test app tests/sysapps/t_ui.

The page: a section, a list row, a read-only row, a segmented choice, a toggle, a stepper, a button, and two app icons (the default one and a custom 48 x 48 bitmap)."""
import tempfile
import unittest
from pathlib import Path

from cli import imaging
from tests.support_sys import REFS_CURRENT, SysHost, check_ref


def image(h):
    with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
        fb = h.fb(str(Path(d) / "x.fb"))
    return imaging.to_image(480, 800, ["white", "black"], fb)


def ink(im, box):
    x, y, w, hh = box
    return sum(1 for v in im.crop((x, y, x + w, y + hh)).convert("L").tobytes() if v < 128)


def last(h, prefix):
    return [line.split(": ", 1)[1] for line in h.logs if ": " + prefix in line][-1]


class Kit(unittest.TestCase):
    def setUp(self):
        self.h = SysHost()
        self.addCleanup(self.h.close)
        self.h.cmd("start")
        self.h.cmd("launch t_ui")

    def test_the_page_matches_its_picture(self):
        check_ref(self, image(self.h), "ui-kit", REFS_CURRENT)

    def test_every_widget_registers_its_own_hotspot_and_returns_the_height_it_used(self):
        # 1 row + 3 choice cells + 2 toggle cells + 2 stepper buttons + 1 button
        self.assertEqual(last(self.h, "hotspots"), "hotspots 9 end_y=588")      # 106 + 34 + 80 + 52 + 96 + 68 + 96 + 56 (the button and 4 px)

    def test_taps_reach_the_function_of_the_hotspot_under_the_finger(self):
        h = self.h
        h.touch(100, 180)
        self.assertEqual(last(h, "tap"), "tap 100,180 -> 網路")
        self.assertEqual(last(h, "row"), "row")
        h.touch(400, 326)                                                    # the third cell of the choice
        self.assertEqual(last(h, "pick"), "pick 3")
        h.touch(420, 400)                                                    # the toggle's "關"
        self.assertEqual(last(h, "toggle"), "toggle false")
        h.touch(60, 490)                                                     # stepper minus
        self.assertEqual(last(h, "stepper"), "stepper 4")
        h.touch(420, 490)                                                    # stepper plus
        self.assertEqual(last(h, "stepper"), "stepper 6")      # the test app does not redraw, so the value is still 5
        h.touch(100, 556)                                                    # the button
        self.assertEqual(last(h, "button"), "button")
        self.assertEqual(h.info()["failures"], 0)

    def test_a_tap_on_nothing_finds_no_hotspot(self):
        self.h.touch(240, 700)
        self.assertTrue(last(self.h, "tap").endswith("-> none"))

    def test_icons_use_the_bitmap_or_draw_the_default_glyph(self):
        im = image(self.h)
        default, custom = (20, 600, 48, 48), (100, 600, 48, 48)
        self.assertGreater(ink(im, default), 1500)                           # a rounded black square with a white character in it
        self.assertLess(ink(im, default), 2304 - 40)
        self.assertEqual(ink(im, custom), 48)                                # the custom 48 x 48 bitmap is a one pixel diagonal

    def test_the_status_bar_and_title_row_are_not_the_apps_business(self):
        im = image(self.h)
        self.assertGreater(ink(im, (0, 36, 480, 2)), 400)
        self.assertGreater(ink(im, (20, 40, 300, 50)), 100)


if __name__ == "__main__":
    unittest.main()
