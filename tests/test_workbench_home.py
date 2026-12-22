"""The workbench's home page: what was done lately, from records the platform keeps anyway; how to start when there is nothing yet; one line when a device needs attention;
the widgets of plugins, which are offered there and are on the page only when the user put them there. Nothing that belongs to one person comes from the platform.
The rules are pure functions in workbench/static/ia.js (node runs the same file as the browser)."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import i18n
from plugins import extensions
from tests.support import ROOT
from tests.test_workbench_ia import NODE, STATIC, js
from vibe.store import Store

NOW = 1797912000                 # 2026-12-22 12:00 (UTC+8)
HOUR, DAY = 3600, 86400


def device(name, **kw):
    d = {"name": name, "label": None, "kind": "device", "added": True, "online": True, "sleepy": False, "link": "online", "last_seen_at": NOW - 5, "battery": None, "owner": None, "source": None,
         "caps": [{"id": "screen", "kind": "display.scene"}], "last_op": None}
    d.update(kw)
    return d


def op(ago, cap, method, app=None):
    return {"at": NOW - ago, "cap": cap, "method": method, "app": app}


def project(name, **kw):
    p = {"name": name, "title": name.title(), "mark": name[0].upper(), "summary": "What it does.", "status": "idle", "queued": 0, "sentence": None, "updated": None, "edited": None, "thumbs": []}
    p.update(kw)
    return p


def installed(app, ago, targets, action="deploy", **kw):
    return dict({"app": app, "title": app.title(), "mark": app[0].upper(), "history": [{"action": action, "at": NOW - ago, "targets": targets}]}, **kw)


def model(lang="en", ready=True, **data):
    d = {"projects": [], "deployments": [], "available": [], "devices": []}
    d.update(data)
    return js("IA.homeModel({...D.d, now: D.now, ready: D.ready})", lang=lang, d=d, now=NOW, ready=ready)


def said(m):
    return [(x["kind"], x["id"], x["what"]) for x in m["recent"]]


@unittest.skipIf(NODE is None, "no node on this machine")
class RecentTests(unittest.TestCase):
    def test_the_newest_is_first_and_every_app_and_device_is_there_once(self):
        m = model("zh-TW", projects=[project("clock", updated=NOW - 5 * HOUR, sentence="字大一點", edited={"at": NOW - 5 * HOUR - 1, "text": "字大一點"}), project("photos", edited={"at": NOW - HOUR, "text": "fix crop"}), project("untouched")],
                  deployments=[installed("clock", 3 * HOUR, ["desk"])],
                  devices=[device("desk", label="書桌", last_op=op(2 * HOUR, "display.scene", "show")), device("wall")])
        self.assertEqual(said(m), [("app", "photos", "改了程式：fix crop"), ("device", "desk", "放了一張畫面上去"), ("app", "clock", "裝到 書桌")])
        self.assertEqual([(x["title"], x["href"]) for x in m["recent"]], [("Photos", "#/make/photos"), ("書桌", "#/node/desk"), ("Clock", "#/make/clock")])
        self.assertIsNone(m["start"])

    def test_the_sentence_is_what_was_done_when_it_is_the_newest(self):
        m = model(projects=[project("clock", updated=NOW - HOUR, sentence="bigger digits", edited={"at": NOW - DAY, "text": "x"}, thumbs=[{"node": "a", "url": "/t.png"}], status="failed", icon="i.png")])
        x = m["recent"][0]
        self.assertEqual((x["what"], x["thumbs"][0]["url"], x["status"], x["icon"]), ("“bigger digits”", "/t.png", "failed", "i.png"))

    def test_an_operation_that_names_an_app_belongs_to_the_app(self):
        m = model(projects=[project("clock")], devices=[device("pda", last_op=op(HOUR, "hub.apps", "install", "clock"))])
        self.assertEqual(said(m), [("app", "clock", "Installed on pda")])
        gone = model(projects=[project("clock")], devices=[device("pda", last_op=op(HOUR, "hub.apps", "remove", "clock"))])
        self.assertEqual(said(gone), [("device", "pda", "Removed Clock")])
        self.assertEqual(said(model(devices=[device("pda", last_op=op(HOUR, "hub.deploy", "retry", "clock"))])), [])      # the install itself is in the app's history

    def test_a_device_an_app_is_tried_on_belongs_to_the_app(self):
        m = model(projects=[project("clock")], devices=[device("clock.desk", owner="clock", source="desk", last_op=op(60, "x.y", "press")), device("desk", label="Desk")])
        self.assertEqual(said(m), [("app", "clock", "Tried on Desk")])

    def test_services_and_devices_that_are_not_added_are_left_out(self):
        m = model(devices=[device("host", caps=[{"id": "text", "kind": "raster.text"}], last_op=op(60, "x.y", "list")), device("new", added=False, last_op=op(60, "display.scene", "show"))])
        self.assertEqual(m["recent"], [])

    def test_an_app_that_is_not_in_the_workspace_keeps_its_title(self):
        x = model(deployments=[installed("shop", HOUR, ["desk"], action="rollback")])["recent"][0]
        self.assertEqual((x["title"], x["what"], x["thumbs"], x["status"]), ("Shop", "Went back to an older version on desk", [], None))

    def test_a_long_past_is_cut(self):
        self.assertEqual(len(model(projects=[project("a%d" % n, updated=NOW - n, sentence="s") for n in range(30)])["recent"]), 9)

    def test_nothing_done_yet_says_how_to_start_but_only_when_that_is_known(self):
        m = model("zh-TW", projects=[project("demo")], devices=[device("desk")])
        self.assertEqual([(s["title"], s["href"]) for s in m["start"]], [("加入裝置", "#/devices/add"), ("看看範例 App", "#/apps")])
        self.assertIsNone(model(ready=False)["start"])

    def test_devices_are_one_line_and_only_when_something_is_wrong(self):
        fine = [device("a"), device("b", online=False, sleepy=True, link="sleeping"), device("c", online=False, link="offline", last_seen_at=NOW - HOUR),
                device("sim", kind="sim", online=False, link="offline", last_seen_at=NOW - 30 * DAY), device("new", kind="unknown", online=False, link="offline", last_seen_at=NOW - 30 * DAY)]
        self.assertIsNone(model(devices=fine)["trouble"])
        one = model("zh-TW", devices=fine + [device("touchbar", label="書桌", online=False, link="offline", last_seen_at=NOW - 30 * DAY)])
        self.assertEqual(one["trouble"], {"text": "1 台裝置要處理：書桌（30 天沒連線）", "href": "#/node/touchbar"})
        two = model("zh-TW", devices=[device("x", online=False, sleepy=True, link="lost", last_seen_at=NOW - 14 * DAY), device("y", battery={"value": 4, "at": NOW})])
        self.assertEqual(two["trouble"], {"text": "2 台裝置要處理：x（14 天沒連線）、y（電量 4%）", "href": "#/devices"})


class EditedTests(unittest.TestCase):
    def test_the_newest_commit_is_when_an_app_was_changed(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "clock"
            app.mkdir()
            store = Store(td, "clock")
            self.assertIsNone(store.edited())                                 # not a repository
            git = lambda *a, at=NOW: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@users.noreply.github.com", *a], cwd=app, check=True, capture_output=True,  # noqa: E731
                                                    env={"PATH": "/usr/bin:/bin", "GIT_COMMITTER_DATE": "%d +0000" % at, "GIT_AUTHOR_DATE": "%d +0000" % at})
            git("init", "-q")
            self.assertIsNone(store.edited())                                 # no commit yet
            git("commit", "-q", "--allow-empty", "-m", "first", at=NOW - 9)
            self.assertEqual(store.edited(), {"at": NOW - 9, "text": "first"})
            git("commit", "-q", "--allow-empty", "-m", "second", "-m", "more words")
            self.assertEqual(store.edited(), {"at": NOW, "text": "second"})


class PageTests(unittest.TestCase):
    def setUp(self):
        self.home = (STATIC / "home.js").read_text(encoding="utf-8")
        self.app = (STATIC / "app.js").read_text(encoding="utf-8")

    def test_home_draws_the_model_and_has_no_device_cards(self):
        self.assertIn("IA.homeModel(", self.home)
        for gone in ("nodeCard", "serviceCard", "IA.sections"):
            self.assertNotIn(gone, self.home)

    def test_the_screens_and_their_controls_are_below_devices(self):
        self.assertIn("parts[1] === 'screens'", self.app)
        self.assertIn("#/devices/screens", (STATIC / "devices.js").read_text(encoding="utf-8"))
        for kept in ("nodeCard", "serviceCard", "Parts.all('screens.head')", "IA.venue"):
            self.assertIn(kept, self.app)

    def test_a_widget_is_offered_and_not_shown_by_itself(self):
        self.assertIn("home.widget ", (STATIC / "parts.js").read_text(encoding="utf-8"))
        self.assertIn("if (!all.length) return;", self.home)                    # without a plugin the page does not even speak of widgets
        self.assertIn("chosen().map(id => all.find(", self.home)                # on the page is what the user chose, nothing else

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_projects_are_asked_for_when_the_page_can_answer(self):
        """vibe.js is loaded before app.js. The first event of its stream asks for the projects, so the stream must not be open before app.js is there: a fast server's first event was lost,
        and the home page showed no app that was edited."""
        script = """
          let open = 0, hello = null, asked = 0;
          globalThis.window = { I18N: { has: () => false } }; globalThis.T = k => k; globalThis.Parts = { all: () => [], add: () => {} }; globalThis.IA = {};
          globalThis.EventSource = class { constructor() { open += 1; } addEventListener(k, fn) { hello = () => fn({ data: '{"type": "hello"}' }); } };
          %s
          const before = open;
          window.EW = { api: async () => { asked += 1; return { projects: [{ name: 'a' }], needs: [], limits: null }; } };
          window.Vibe.connect(); hello();
          setTimeout(() => console.log(JSON.stringify([before, open, asked, window.Vibe.loaded, window.Vibe.projects.length])), 0);
        """ % (STATIC / "vibe.js").read_text(encoding="utf-8")
        r = subprocess.run([NODE, "-e", script], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "[0,1,1,true,1]"), r.stderr)
        self.assertLess(self.app.index("window.EW = {"), self.app.index("window.Vibe.connect()"))

    def test_a_plugin_reaches_the_home_page_only_as_a_widget(self):
        """The page itself shows what this workbench did; whatever a person's own plugin knows is a part (`home.widget`) that the person adds."""
        self.assertEqual([p for p in extensions.points() if p.startswith("home")], [])
        self.assertNotIn('"home":', (ROOT / "workbench" / "core.py").read_text(encoding="utf-8"))      # the page's data has no list of its own from a plugin


if __name__ == "__main__":
    unittest.main()
