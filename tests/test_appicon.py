"""App icons (tools/appicon.py): 48 x 48, 1 bit, 288 bytes in the format of a mask element; the `icon` declaration of app.toml; the packager; the placeholders of the system apps."""
import random
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from tests.support import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import appicon  # noqa: E402
import embed_sysapps  # noqa: E402
from hub import apphost  # noqa: E402


class Format(unittest.TestCase):
    def test_pack_and_unpack_are_inverse_and_the_size_is_288_bytes(self):
        rnd = random.Random(7)
        img = Image.new("1", (48, 48), 1)
        for _ in range(500):
            img.putpixel((rnd.randrange(48), rnd.randrange(48)), 0)
        data = appicon.pack(img)
        self.assertEqual(len(data), 288)
        self.assertEqual(appicon.unpack(data).tobytes(), img.tobytes())

    def test_bit_order_is_the_mask_element_order(self):
        img = Image.new("1", (48, 48), 1)
        img.putpixel((0, 0), 0)                    # top left: most significant bit of byte 0
        img.putpixel((47, 1), 0)                   # row 1, last pixel: least significant bit of byte 11
        data = appicon.pack(img)
        self.assertEqual((data[0], data[11]), (0x80, 0x01))
        self.assertEqual(sum(bin(b).count("1") for b in data), 2)

    def test_only_48_by_48_is_accepted(self):
        with self.assertRaises(appicon.IconError):
            appicon.pack(Image.new("1", (47, 48), 1))
        with self.assertRaises(appicon.IconError):
            appicon.unpack(b"\0" * 287)

    def test_transparent_is_white_and_gray_rounds_to_black_or_white(self):
        img = Image.new("RGBA", (48, 48), (0, 0, 0, 0))                     # fully transparent
        img.putpixel((1, 1), (0, 0, 0, 255))                                  # black
        img.putpixel((2, 1), (100, 100, 100, 255))                            # dark gray
        img.putpixel((3, 1), (200, 200, 200, 255))                            # light gray
        data = appicon.pack(img)
        row = appicon.unpack(data).convert("L")
        self.assertEqual([row.getpixel((x, 1)) for x in (0, 1, 2, 3)], [255, 0, 0, 255])
        self.assertEqual(sum(bin(b).count("1") for b in data), 2)

    def test_load_reads_png_and_names_the_file_on_error(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            good, bad, junk = Path(d) / "a.png", Path(d) / "b.png", Path(d) / "c.png"
            Image.new("1", (48, 48), 0).save(good)
            Image.new("1", (10, 10), 0).save(bad)
            junk.write_bytes(b"not a picture")
            self.assertEqual(appicon.load(good), b"\xff" * 288)
            for p in (bad, junk, Path(d) / "missing.png"):
                with self.assertRaises(appicon.IconError) as cm:
                    appicon.load(p)
                self.assertIn(p.name, str(cm.exception))


class Declaration(unittest.TestCase):
    def app(self, d, icon=None, extra=""):
        (Path(d) / "main.lua").write_text("local weave = require 'weave'\n", encoding="utf-8")
        (Path(d) / "app.toml").write_text('id = "x"\n%s%s\n' % ('icon = "%s"\n' % icon if icon else "", extra), encoding="utf-8")
        return Path(d)

    def test_icon_is_a_relative_path_to_an_existing_file(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            Image.new("1", (48, 48), 1).save(Path(d) / "icon.png")
            self.assertEqual(apphost.load_app(self.app(d, "icon.png"))["icon"], "icon.png")
            self.assertIsNone(apphost.load_app(self.app(d))["icon"])
            for bad in ("missing.png", "../icon.png", "/etc/passwd"):
                with self.assertRaises(apphost.AppError):
                    apphost.load_app(self.app(d, bad))

    def test_ui_and_refresh_declarations(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            spec = apphost.load_app(self.app(d))
            self.assertEqual((spec["ui"], spec["refresh"]), ({"chrome": "full"}, None))
            spec = apphost.load_app(self.app(d, extra='[ui]\nchrome = "bare"\n[refresh]\nmin_seconds = 60\nmax_seconds = 600\n'))
            self.assertEqual((spec["ui"]["chrome"], spec["refresh"]), ("bare", {"min_seconds": 60, "max_seconds": 600}))
            for bad in ('[ui]\nchrome = "huge"\n', '[ui]\nother = 1\n', '[refresh]\n', '[refresh]\nmin_seconds = 600\nmax_seconds = 60\n',
                        '[refresh]\nmin_seconds = 0\n', '[refresh]\nmin_seconds = "5"\n', '[refresh]\nevery = 5\n'):
                with self.assertRaises(apphost.AppError, msg=bad):
                    apphost.load_app(self.app(d, extra=bad))


class Packager(unittest.TestCase):
    def test_system_apps_carry_their_icon_and_the_others_none(self):
        apps = embed_sysapps.load_apps([ROOT / "firmware" / "sysapps"])
        for name in ("settings", "about"):
            self.assertEqual(apps[name]["icon"], appicon.load(ROOT / "firmware" / "sysapps" / name / "icon.png"))
            self.assertEqual(len(apps[name]["icon"]), 288)
        self.assertIsNone(apps["home"]["icon"])

    def test_the_generated_table_has_the_icon_bytes(self):
        from contract import cbor
        from runtime import app_manifest
        apps = embed_sysapps.load_apps([ROOT / "firmware" / "sysapps"])
        icons = {k: cbor.loads(app_manifest.manifest(a, a["files"])).get("icon") for k, a in apps.items()}     # the icon is in the manifest the device reads
        self.assertEqual(len(icons["settings"]), 288)
        self.assertEqual(len(icons["about"]), 288)
        self.assertIsNone(icons["home"])

    def test_a_bad_icon_stops_the_build_with_the_file_name(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            app = Path(d) / "x"
            app.mkdir()
            (app / "main.lua").write_text("", encoding="utf-8")
            (app / "app.toml").write_text('id = "x"\nicon = "icon.png"\n', encoding="utf-8")
            Image.new("1", (20, 20), 1).save(app / "icon.png")
            with self.assertRaises(embed_sysapps.EmbedError) as cm:
                embed_sysapps.load_apps([d])
            self.assertIn("icon.png", str(cm.exception))

    def test_placeholders_are_deterministic_and_follow_the_rules(self):
        for kind in ("settings", "about"):
            a, b = appicon.pack(appicon.placeholder(kind)), appicon.pack(appicon.placeholder(kind))
            self.assertEqual(a, b)
            ink = sum(bin(x).count("1") for x in a)
            self.assertTrue(200 < ink < 1400, ink)                          # a real picture, not blank and not a black square
        with self.assertRaises(appicon.IconError):
            appicon.placeholder("nope")


if __name__ == "__main__":
    unittest.main()
