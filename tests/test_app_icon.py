"""The icon of an app for people (hub/appicons.py): `icon` (48 x 48, 1 bit, what a device draws) and `icon_color` (the workbench) of app.toml, how the
loader checks them, how a list of apps carries them and how the workbench gets the picture. An app without one keeps the tile with its character."""
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from hub import appicons, apppack
from hub.apphost import AppError, load_app
from hub.control import HubControl
from plugins import sources
from plugins.gitsource import list_apps
from tests.paths import ROOT, TEST_BOARDS
from tests.support import build
from tests.support_async import TOKEN, HubEnv
from tests.support_deploy import SHOW_LUA, SHOW_TOML
from tests.test_workbench import Http
from tests.test_workbench_deploy import Base, WbProd, run
from tools import appicon
from workbench import server
from workbench.core import Workbench

NODE = shutil.which("node")
STATIC = ROOT / "workbench" / "static"


def mono(path, size=48):
    img = Image.new("1", (size, size), 1)
    for k in range(8, size - 8):
        img.putpixel((k, k), 0)
    img.save(path)


def color(path, size=(128, 128), fill=(20, 120, 90)):
    Image.new("RGB", size, fill).save(path)


def app(base, name, head="", files=()):
    d = Path(base) / name
    d.mkdir()
    (d / "app.toml").write_text('%s\n%s' % (head, SHOW_TOML % name), encoding="utf-8")
    (d / "main.lua").write_text(SHOW_LUA % ("x", "x"), encoding="utf-8")
    for make, f in files:
        make(d / f)
    return d


BOTH = 'icon = "icon.png"\nicon_color = "icon-color.png"'
FILES = ((mono, "icon.png"), (color, "icon-color.png"))


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)


class Declaration(Case):
    def test_both_icons_are_read_and_none_is_fine(self):
        spec = load_app(app(self.tmp, "both", BOTH, FILES))
        self.assertEqual((spec["icon"], spec["icon_color"]), ("icon.png", "icon-color.png"))
        spec = load_app(app(self.tmp, "plain"))
        self.assertEqual((spec["icon"], spec["icon_color"]), (None, None))

    def test_a_file_outside_the_limits_is_refused_and_the_message_names_the_key(self):
        def noisy(p):
            Image.effect_noise((256, 256), 90).convert("RGB").save(p)
        bad = [("icon", "icon.png", lambda p: mono(p, 64), "48"),
               ("icon", "icon.gif", lambda p: Image.new("1", (48, 48), 1).save(p), "PNG"),
               ("icon", "missing.png", None, "missing.png"),
               ("icon_color", "c.png", lambda p: color(p, (64, 64)), "96"),
               ("icon_color", "c.png", lambda p: color(p, (512, 512)), "256"),
               ("icon_color", "c.png", lambda p: color(p, (128, 96)), "square"),
               ("icon_color", "c.png", noisy, "KB"),
               ("icon_color", "c.png", lambda p: p.write_bytes(b"not a picture"), "c.png"),
               ("icon_color", "c.svg", lambda p: p.write_text("<svg/>"), "PNG"),
               ("icon_color", "../c.png", None, "icon_color")]
        for i, (key, name, make, says) in enumerate(bad):
            d = app(self.tmp, "b%d" % i, '%s = "%s"' % (key, name), [(make, name)] if make else ())
            with self.assertRaises(AppError, msg=(key, name, says)) as e:
                load_app(d)
            self.assertIn(key, str(e.exception))
            self.assertIn(says, str(e.exception))

    def test_a_package_for_a_device_has_the_1_bit_icon_and_not_the_colour_one(self):
        d = app(self.tmp, "both", BOTH, FILES)
        files = apppack.pack(d)
        self.assertIn("icon.png", files)
        self.assertNotIn("icon-color.png", files)


class Rows(Case):
    def rows(self):
        return {r["id"]: r for r in list_apps(sources.workspace_source(Path(self.tmp)))}

    def test_a_list_says_which_picture_and_not_the_picture_itself(self):
        app(self.tmp, "both", BOTH, FILES)
        app(self.tmp, "device", 'icon = "icon.png"', FILES[:1])
        app(self.tmp, "plain")
        rows = self.rows()
        self.assertIsNone(rows["plain"]["icon"])
        self.assertEqual((rows["both"]["icon"]["color"], rows["device"]["icon"]["color"]), (True, False))
        self.assertLess(len(json.dumps(rows["both"]["icon"])), 60)
        self.assertEqual(appicons.png(rows["both"]["icon"]["id"]), (Path(self.tmp) / "both" / "icon-color.png").read_bytes())

    def test_the_1_bit_picture_is_the_one_a_device_draws(self):
        d = app(self.tmp, "device", 'icon = "icon.png"', FILES[:1])
        img = Image.open(io.BytesIO(appicons.png(self.rows()["device"]["icon"]["id"])))
        self.assertEqual(appicon.pack(img), appicon.load(d / "icon.png"))
        self.assertEqual(img.convert("RGBA").getpixel((0, 0))[3], 0)                   # paper is transparent

    def test_a_new_picture_has_a_new_id_and_a_broken_one_gives_none(self):
        d = app(self.tmp, "both", BOTH, FILES)
        one = self.rows()["both"]["icon"]["id"]
        color(d / "icon-color.png", (160, 160), (200, 30, 30))
        self.assertNotEqual(self.rows()["both"]["icon"]["id"], one)
        (d / "icon-color.png").write_bytes(b"half a file")
        self.assertFalse(self.rows()["both"]["icon"]["color"])                         # the 1-bit one is still there
        (d / "icon.png").unlink()
        self.assertIsNone(self.rows()["both"]["icon"])


class Workbench_(Base):
    """What the browser gets: rows that name a picture, and the picture. The Hub and the workbench are two processes, so what the workbench does not have itself it asks for."""

    async def asked(self, http, key):
        """(status, body) of the picture when the workbench has nothing itself; the Hub still has it."""
        with mock.patch("workbench.core.appicons", mock.Mock(png=lambda key: None)):
            return await http.get("/api/icon/%s.png" % key)

    def test_apps_in_development(self):
        async def go():
            tmp = Path(tempfile.mkdtemp(dir="/var/tmp"))
            self.addCleanup(shutil.rmtree, tmp, True)
            app(tmp, "both", BOTH, FILES)
            app(tmp, "plain")
            async with HubEnv(self) as env:
                ctl = HubControl(env.hub, tmp)
                wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}, TEST_BOARDS, "attached")
                await wb.start()
                srv = server.build(wb)
                await srv.start()
                try:
                    http = Http(srv.port)
                    rows = {a["id"]: a for a in (await http.gj("/api/state"))[1]["apps"]}
                    self.assertIsNone(rows["plain"]["icon"])
                    want = (tmp / "both" / "icon-color.png").read_bytes()
                    self.assertEqual(await self.asked(http, rows["both"]["icon"]["id"]), (200, want))
                    self.assertEqual((await http.get("/api/icon/%s.png" % rows["both"]["icon"]["id"])), (200, want))
                    self.assertEqual((await http.get("/api/icon/%s.png" % ("0" * 16)))[0], 404)
                finally:
                    await srv.stop()
                    await wb.stop()
                    await ctl.shutdown()
        run(go())

    def test_installed_apps_and_apps_that_could_be_installed(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                for name in ("shown", "free", "plain"):
                    d = env.repo.app_dir(name)
                    d.mkdir()
                    mono(d / "icon.png")
                    color(d / "icon-color.png")
                    env.repo.show_app(name, "x", toml=("" if name == "plain" else BOTH + "\n") + SHOW_TOML % name)
                await env.add_node("e1")
                self.assertTrue((await env.deploy("shown", ["e1"]))["ok"])
                p = (await t.http.gj("/api/deploy/state"))[1]
                got = {**{d["app"]: d["icon"] for d in p["deployments"]}, **{a["id"]: a["icon"] for a in p["available"]}}
                self.assertIsNone(got["plain"])
                for name in ("shown", "free"):
                    self.assertTrue(got[name]["color"], name)
                    self.assertEqual(await self.asked(t.http, got[name]["id"]), (200, (env.repo.app_dir(name) / "icon-color.png").read_bytes()))
                shutil.rmtree(env.repo.app_dir("shown"))                                 # the source is gone: the installed version still has its picture
                p = (await t.http.gj("/api/deploy/state"))[1]
                self.assertEqual(p["deployments"][0]["icon"], got["shown"])
        run(go())


@unittest.skipIf(NODE is None, "no node on this computer")
class Page(unittest.TestCase):
    """workbench/static/appicon.js: the one place that draws an app's icon."""

    def view(self, row, then=""):
        prog = """
const el = (tag, attrs, ...kids) => ({ tag, attrs: attrs || {}, kids: kids.flat().filter(k => k != null), on: {}, addEventListener(e, f) { this.on[e] = f; }, replaceWith(x) { this.replaced = x; }, replaceChildren(...k) { this.kids = k; },
  classList: { remove() {} } });
globalThis.window = { EW: { h: el, store: {} } };
require(%s);
const v = window.AppIcon.view(%s);
%s
process.stdout.write(JSON.stringify(v));""" % (json.dumps(str(STATIC / "appicon.js")), json.dumps(row), then)
        r = subprocess.run([NODE, "-"], input=prog, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_picture_when_there_is_one_and_the_character_otherwise(self):
        v = self.view({"title": "Comfort", "mark": "C", "icon": {"id": "ab" * 8, "color": True}})
        self.assertEqual((v["kids"][0]["tag"], v["kids"][0]["attrs"]["src"]), ("img", "/api/icon/%s.png" % ("ab" * 8)))
        self.assertIn("color", v["attrs"]["class"])
        self.assertNotIn("color", self.view({"mark": "C", "icon": {"id": "ab" * 8, "color": False}})["attrs"]["class"])
        self.assertEqual(self.view({"title": "Comfort", "mark": "C", "icon": None})["kids"], ["C"])
        self.assertEqual(self.view({"title": "Comfort"})["kids"], ["C"])                # a row from an older Hub

    def test_a_picture_that_cannot_be_loaded_becomes_the_character(self):
        self.assertEqual(self.view({"mark": "C", "icon": {"id": "ab" * 8, "color": True}}, "v.kids[0].on.error();")["kids"], ["C"])

    def test_every_list_of_apps_uses_it(self):
        for f in ("apps.js", "vibe.js", "deploy.js", "launcher.js", "app.js", "devices.js"):
            self.assertIn("AppIcon.", (STATIC / f).read_text(encoding="utf-8"), f)
        self.assertIn("'/appicon.js'", (STATIC / "index.html").read_text(encoding="utf-8"))

    def test_a_line_of_an_app_does_not_stretch_its_icon(self):
        rule = next(line for line in (STATIC / "deploy.css").read_text(encoding="utf-8").splitlines() if line.startswith(".dp-line > span:not("))
        self.assertIn(".app-icon", rule.split("{")[0])                                 # only the text of the line grows


class Examples(unittest.TestCase):
    def test_every_example_has_both_icons(self):
        dirs = sorted(p.parent for p in (ROOT / "examples").glob("*/app.toml"))
        self.assertTrue(dirs)
        for d in dirs:
            spec = load_app(d)
            self.assertTrue(spec["icon"] and spec["icon_color"], d.name)
            ink = sum(bin(b).count("1") for b in appicon.load(d / spec["icon"]))
            self.assertTrue(200 < ink < 1400, (d.name, ink))                           # a picture, not a speck and not a black square


if __name__ == "__main__":
    unittest.main()
