"""The workbench's launcher page over HTTP: /api/launcher/... against a Live Hub and a fake launcher on this computer, and how the page is wired in."""
import re
import shutil
import subprocess
import unittest

import i18n
from tests.support import ROOT
from tests.support_async import TOKEN as SIM_TOKEN, HubEnv
from tests.paths import TEST_BOARDS
from tests.test_launcher import GRID, SHA, FakeToy, LauncherEnv
from tests.test_workbench import Http
from tests.test_workbench_deploy import Base, WbProd, run
from workbench import server
from workbench.core import Workbench


class WbLauncher(WbProd):
    def __init__(self):
        self.env = LauncherEnv()


class LauncherRoutes(Base):
    def test_list_install_switch_remove_through_the_workbench(self):
        async def go():
            with FakeToy() as toy:
                async with WbLauncher() as t:
                    apps = "/api/launcher/apps?launcher=" + toy.url
                    st, r = await t.http.gj(apps)
                    self.assertEqual((st, r["apps"], r["active"], r["free"]), (200, [], "", GRID))
                    st, r = await t.http.post("/api/launcher/install", {"launcher": toy.url, "file": toy.url + "/f.bin", "size": 1000, "sha256": SHA, "name": "demo", "version": "1.2"})
                    self.assertEqual(st, 200, r)
                    rid = r["id"]
                    st, r = await t.http.gj(apps)
                    self.assertEqual([(a["id"], a["name"], a["version"]) for a in r["apps"]], [(rid, "demo", "1.2")])
                    self.assertEqual((await t.http.post("/api/launcher/switch", {"launcher": toy.url, "id": rid}))[0], 200)
                    self.assertEqual((await t.http.gj(apps))[1]["active"], rid)
                    st, r = await t.http.post("/api/launcher/remove", {"launcher": toy.url, "id": rid})
                    self.assertEqual((st, r["free"]), (200, GRID))
        run(go())

    def test_every_refusal_is_a_sentence_in_the_language_of_the_page(self):
        async def go():
            with FakeToy() as toy:
                async with WbLauncher() as t:
                    inst = {"launcher": toy.url, "file": toy.url + "/f.bin", "size": 1000, "sha256": SHA}
                    for lang in i18n.LANGS:
                        for path, body, status, key in (
                                ("switch", {"launcher": toy.url, "id": "a9"}, 409, "launch.err.not_found"),
                                ("remove", {"launcher": "http://127.0.0.1:1", "id": "a9"}, 409, "launch.err.unreachable"),
                                ("install", dict(inst, size=GRID + 1), 409, "launch.err.no_space"),
                                ("install", dict(inst, size=9999), 409, "launch.err.busy"),
                                ("install", dict(inst, sha256="zz"), 409, "launch.err.bad_args"),
                                ("install", dict(inst, size="big"), 400, "srv.bad_launcher_args"),
                                ("switch", {"launcher": toy.url}, 400, "srv.bad_launcher_args")):
                            st, r = await t.http.post("/api/launcher/%s?lang=%s" % (path, lang), body)
                            self.assertEqual((st, r["error"]), (status, i18n.t(key, lang)))
        run(go())

    def test_a_simulated_hub_says_that_the_live_hub_is_needed(self):
        async def go():
            async with HubEnv(self) as env:
                wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": SIM_TOKEN}, TEST_BOARDS, "attached")
                await wb.start()
                srv = server.build(wb)
                await srv.start()
                try:
                    for lang in i18n.LANGS:
                        st, r = await Http(srv.port).gj("/api/launcher/apps?launcher=http://127.0.0.1:1&lang=" + lang)
                        self.assertEqual((st, r["error"]), (409, i18n.t("srv.launcher_no_live", lang)))
                finally:
                    await srv.stop()
                    await wb.stop()
        run(go())


class LauncherPage(unittest.TestCase):
    STATIC = ROOT / "workbench" / "static"

    def read(self, name):
        return (self.STATIC / name).read_text(encoding="utf-8")

    def test_the_page_is_wired_in_and_asks_in_the_page(self):
        html, app, dev, page = self.read("index.html"), self.read("app.js"), self.read("devices.js"), self.read("launcher.js")
        self.assertIn("/launcher.js", html)
        self.assertIn("/launcher.css", html)
        self.assertIn("window.Launcher.Page", app)
        self.assertIn("#/devices/launcher", dev)
        self.assertIn("sys.launcher", dev)
        for route in ("apps", "install", "switch", "remove"):
            self.assertIn("/api/launcher/" + route, page)
        self.assertIsNone(re.search(r"\bconfirm\(", page))                       # not the browser's own dialog
        if shutil.which("node"):
            r = subprocess.run(["node", "--check", str(self.STATIC / "launcher.js")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
