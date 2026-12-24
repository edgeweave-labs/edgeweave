"""App sources (plugins/appsource.py, docs/guides/write-a-plugin.md "App sources"): the two built-in sources are sources like any other, a plugin can
declare more in plugin.toml, and an app of such a source goes the whole way: listed, checked, deployed to a simulated device and read back.
The test plugin (tests/plugin_appsource/) is a source without git and without a working folder."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import plugins
from cli import main as cli_main
from hub import deploysrc as SRC
from plugins import extensions
from plugins import sources as plugin_sources
from plugins.appsource import AppSource
from tests.support import ROOT, build
from tests.support_deploy import ProdEnv

SHELF = ROOT / "tests" / "plugin_appsource"


def run(coro, t=120):
    return asyncio.run(asyncio.wait_for(coro, t))


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-appsrc-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(plugins.configure)
        (self.tmp / "ws").mkdir()

    def with_shelf(self):
        plugins.configure(plugins=[SHELF], workspace=self.tmp / "ws")


class BuiltInSourcesTests(Case):
    def test_workspace_and_examples_are_the_two_built_in_sources(self):
        plugins.configure(workspace=self.tmp / "ws")
        srcs = plugin_sources.app_sources()
        self.assertEqual([(s.kind, s.label, s.tag, s.origin) for s in srcs],
                         [("workspace", "Mine", "mine", "builtin"), ("example", "Example", "example", "builtin")])
        self.assertTrue(all(isinstance(s, AppSource) for s in srcs))

    def test_every_folder_under_examples_with_an_app_toml_is_listed_by_the_examples_source(self):
        """Examples are one folder per app directly under examples/ (no groups): a nested folder would be invisible to every app source."""
        want = sorted(p.parent.name for p in (ROOT / "examples").glob("*/app.toml"))
        self.assertNotIn("metalio-brief", want)          # the device examples belong to the device product
        self.assertEqual([p.parent.name for p in (ROOT / "examples").rglob("app.toml")].count("brief"), 0)
        self.assertEqual(len(list((ROOT / "examples").rglob("app.toml"))), len(want), "an app.toml deeper than examples/<app>/")
        src = plugin_sources.examples_source()
        self.assertEqual(sorted(d.name for d in src.app_dirs()), want)
        self.assertEqual(sorted(r["id"] for r in src.list_apps()), want)
        for name in want:
            self.assertIsNotNone(src.locate(name), name)

    def test_an_example_has_a_version_and_its_files_come_out_of_that_version(self):
        src = plugin_sources.examples_source()
        rows = {r["id"]: r for r in src.list_apps()}
        self.assertIn("comfort", rows)
        loc = src.locate("comfort")
        sha = src.resolve(loc)
        self.assertEqual(sha[:8], rows["comfort"]["version"])
        self.assertEqual(src.versions(loc, 1)[0]["version"], sha)
        dest = src.extract(loc, sha, self.tmp / "out")
        self.assertTrue((dest / "app.toml").is_file())


class PluginSourceTests(Case):
    def test_a_plugin_source_comes_after_the_built_in_ones_with_the_name_plugin_toml_gives_it(self):
        self.with_shelf()
        srcs = plugin_sources.app_sources()
        self.assertEqual([s.kind for s in srcs], ["workspace", "example", "shelf.apps"])
        shelf = srcs[2]
        self.assertEqual((shelf.label, shelf.tag, shelf.origin), ("Shelf", "other", "plugin:shelf"))
        self.assertEqual(shelf.describe(), {"kind": "shelf.apps", "label": "Shelf", "tag": "other"})
        self.assertEqual(plugins.discover().get("shelf").describe()["extensions"], {"app_source": ["shelf.apps"]})
        self.assertIsNone(plugin_sources.find_app("shelf-hello")[0])        # nothing to run or test locally: it has no working folder

    def test_the_source_lists_versions_and_hands_out_the_files_of_a_version(self):
        self.with_shelf()
        shelf = plugin_sources.app_sources()[2]
        self.assertEqual([(r["id"], r["version"]) for r in shelf.list_apps()], [("shelf-hello", "v2"), ("shelf-quiet", "v1")])
        loc = shelf.locate("shelf-hello")
        self.assertEqual((SRC.resolve(loc), SRC.resolve(loc, "v1")), ("v2", "v1"))
        self.assertEqual([r["version"] for r in SRC.log(loc)], ["v2", "v1"])
        self.assertEqual(SRC.subject(loc, "v1"), "shelf-hello: one")                      # the defaults come from versions()
        self.assertEqual(SRC.content_ids(loc, ["v1", "v2"]), {"v1": "v1", "v2": "v2"})
        self.assertFalse(SRC.dirty(loc))
        self.assertIn("one", (SRC.extract(loc, "v1", self.tmp / "v1") / "main.lua").read_text(encoding="utf-8"))
        with self.assertRaises(SRC.SourceError):
            SRC.resolve(loc, "v9")
        self.assertIsNone(shelf.locate("nope"))

    def test_the_hub_refuses_a_version_id_that_is_not_a_plain_name(self):
        class Evil(AppSource):
            def resolve(self, loc, version=None):
                return "../../etc"
        loc = Evil().missing("x")
        with self.assertRaises(SRC.SourceError):
            SRC.resolve(loc)
        with self.assertRaises(SRC.SourceError):
            SRC.extract(loc, "a/b", self.tmp / "o")

    def test_a_workspace_app_is_listed_before_a_plugin_source_and_wins_a_name_clash(self):
        self.with_shelf()
        loc = plugin_sources.app_sources()[0]
        self.assertEqual(loc.kind, "workspace")                             # first in precedence: a plugin cannot shadow your own apps

    def test_weave_plugins_shows_the_source_with_its_name(self):
        self.with_shelf()
        lang = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en"})
        lang.start()
        self.addCleanup(lang.stop)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli_main.main(["plugins"])
        text = out.getvalue()
        self.assertIn("Shelf", text)
        self.assertIn("plugin shelf", text)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli_main.main(["plugins", "--json"])
        data = json.loads(out.getvalue())
        self.assertEqual([(s["kind"], s["label"], s["origin"]) for s in data["app_sources"]],
                         [("workspace", "Mine", "builtin"), ("example", "Example", "builtin"), ("shelf.apps", "Shelf", "plugin:shelf")])


class RefusalTests(Case):
    def refused(self, toml_extra, module_body=None, module="badmod"):
        d = self.tmp / "p"
        d.mkdir()
        (d / "plugin.toml").write_text('id = "bad"\nrequires_contract = 0\n' + toml_extra, encoding="utf-8")
        if module_body is not None:
            (d / (module + ".py")).write_text(module_body, encoding="utf-8")
            self.addCleanup(sys.modules.pop, module, None)
        plugins.configure(plugins=[d], workspace=self.tmp / "ws")
        return d

    def test_a_source_must_be_named_after_its_plugin_and_say_where_its_code_is(self):
        for extra in ('[extensions.app_source."other.x"]\nmodule = "m"\n', '[extensions.app_source."bad.x"]\nlabel = "L"\n', '[extensions.app_source."bad.x"]\nmodule = "m"\ntag = "nice"\n',
                      '[extensions.app_source."bad.x"]\nmodule = "m"\nextra = 1\n'):
            with self.subTest(extra=extra):
                self.refused(extra)
                d = plugins.discover()
                self.assertEqual(d.loaded, [])
                self.assertEqual(len(d.rejected), 1)
                plugins.configure()
                shutil.rmtree(self.tmp / "p")

    def test_a_source_that_fails_to_load_is_skipped_and_the_reason_is_kept(self):
        self.refused('[extensions.app_source."bad.x"]\nmodule = "badmod_boom"\n', "def register_extensions(reg):\n    raise RuntimeError('boom')\n", "badmod_boom")
        srcs = plugin_sources.app_sources()
        self.assertEqual([s.kind for s in srcs], ["workspace", "example"])
        self.assertIn("boom", extensions.errors()["bad"])

    def test_a_module_may_only_add_what_plugin_toml_declares(self):
        self.refused('[extensions.app_source."bad.x"]\nmodule = "badmod_other"\n',
                     "from plugins.appsource import AppSource\ndef register_extensions(reg):\n    reg.add('app_source', 'bad.y', AppSource())\n", "badmod_other")
        self.assertEqual(len(plugin_sources.app_sources()), 2)
        self.assertIn("declares no app_source", extensions.errors()["bad"])

    def test_a_plugin_that_carries_an_apps_folder_is_still_refused(self):
        d = self.refused('[extensions.app_source."bad.x"]\nmodule = "badmod"\n', "def register_extensions(reg):\n    pass\n")
        (d / "apps").mkdir()
        plugins.configure(plugins=[d])
        self.assertIn("does not carry apps", plugins.discover().rejected[0]["reason"])


class GenericPointTests(Case):
    """App sources are one extension point of plugins/extensions.py, not a mechanism of their own: a new point works the same way."""

    def test_a_new_point_needs_no_new_machinery(self):
        class Probe:
            seen = None

        point = extensions.define(extensions.Point("probe", Probe, attach=lambda obj, ext_id, decl, plugin_id: setattr(obj, "seen", (ext_id, decl["label"], plugin_id))))
        self.addCleanup(extensions._points.pop, "probe", None)
        d = self.tmp / "p"
        d.mkdir()
        (d / "plugin.toml").write_text('id = "pr"\nrequires_contract = 0\n[extensions.probe."pr.one"]\nlabel = "One"\nmodule = "probemod"\n', encoding="utf-8")
        (d / "probemod.py").write_text("from tests.test_app_sources import GenericPointTests as G\ndef register_extensions(reg):\n    reg.add('probe', 'pr.one', G.made)\n", encoding="utf-8")
        self.addCleanup(sys.modules.pop, "probemod", None)
        GenericPointTests.made = point.base()
        plugins.configure(plugins=[d], workspace=self.tmp / "ws")
        extensions.load()
        self.assertEqual(extensions.get("probe"), [GenericPointTests.made])
        self.assertEqual(GenericPointTests.made.seen, ("pr.one", "One", "pr"))

    def test_an_unknown_point_or_a_wrong_object_is_refused(self):
        d = self.tmp / "q"
        d.mkdir()
        (d / "plugin.toml").write_text('id = "qq"\nrequires_contract = 0\n[extensions.nonsense."qq.x"]\nmodule = "m"\n', encoding="utf-8")
        plugins.configure(plugins=[d])
        rej = plugins.discover().rejected
        self.assertEqual(len(rej), 1)
        self.assertIn("unknown extension point", rej[0]["reason"])


class ShelfDeployTests(Case):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def test_an_app_of_a_plugin_source_is_listed_checked_deployed_and_read_back(self):
        self.with_shelf()

        async def go():
            async with ProdEnv(repo=self.tmp / "ws") as env:
                env.deployer.sources = plugin_sources.app_sources()
                await env.add_node("e1")
                st = await env.call("status")                                         # what the workbench shows as "not installed yet"
                rows = {x["id"]: x for x in st["available"]}
                self.assertEqual(rows["shelf-hello"]["source"], {"kind": "shelf.apps", "label": "Shelf", "tag": "other"})
                self.assertEqual(rows["shelf-hello"]["version"], "v2")
                self.assertIn("comfort", rows)                                        # the built-in sources are still there
                self.assertEqual(rows["comfort"]["source"]["label"], "Example")
                chk = await env.call("check", app="shelf-hello", nodes=["e1"])
                self.assertTrue(chk["ok"], chk)
                self.assertEqual((chk["version"], chk["subject"]), ("v2", "shelf-hello: two"))
                v = await env.call("versions", app="shelf-hello")
                self.assertEqual([x["version"] for x in v["versions"]], ["v2", "v1"])
                r = await env.deploy("shelf-hello", ["e1"])
                self.assertTrue(r["ok"], r)
                d = r["deployment"]
                self.assertEqual((d["state"], d["version"], d["source"]["label"]), ("running", "v2", "Shelf"))
                ev = d["targets"][0]["evidence"]
                two = await env.shot("e1")
                self.assertTrue(ev["sha256_verified"])
                self.assertEqual(ev["sha256"], two["sha256"])                         # read back: the picture on the node is the one the evidence says
                r1 = await env.deploy("shelf-hello", ["e1"], version="v1")           # an older version of the same source
                self.assertTrue(r1["ok"], r1)
                self.assertEqual(r1["deployment"]["version"], "v1")
                self.assertNotEqual((await env.shot("e1"))["sha256"], two["sha256"])
                bad = await env.call("check", app="shelf-hello", nodes=["e1"], version="v9")
                self.assertFalse(bad["ok"])
        run(go())


class CliFolderArgumentTests(Case):
    """`weave hub --app DIR`、`weave app run DIR` 的參數是資料夾（docs/reference/cli.md）：不帶斜線的
    現有資料夾照公開版直接用，不可因為同名而改跑 workspace/examples 的 App。
    `weave app test`、`weave app pack` 的參數是名稱：公開版的查法（resolve_app）不變，釘在這裡。"""

    def setUp(self):
        super().setUp()
        plugins.configure(workspace=self.tmp / "ws")
        self.here = os.getcwd()
        self.addCleanup(os.chdir, self.here)
        os.chdir(self.tmp)
        self.make_app("good", "good-one")
        self.make_app("comfort", "my-own-app")   # 與 examples/comfort 同名、id 不同

    def make_app(self, folder, app_id):
        d = self.tmp / folder
        d.mkdir()
        (d / "app.toml").write_text('id = "%s"\n' % app_id)
        (d / "main.lua").write_text("-- nothing yet\n")

    def test_a_bare_folder_name_is_the_folder_itself(self):
        self.assertEqual(plugin_sources.resolve_cli_folder("good"), (self.tmp / "good").resolve())
        self.assertEqual(plugin_sources.resolve_cli_folder("./good"), (self.tmp / "good").resolve())

    def test_a_bare_folder_wins_over_an_examples_app_of_the_same_name(self):
        self.assertEqual(plugin_sources.resolve_cli_folder("comfort"), (self.tmp / "comfort").resolve())

    def test_a_name_without_a_local_folder_still_comes_from_the_sources(self):
        self.assertEqual(plugin_sources.resolve_cli_folder("comfort"), (self.tmp / "comfort").resolve())   # 資料夾在，先用資料夾
        (self.tmp / "comfort" / "app.toml").unlink()
        self.assertEqual(plugin_sources.resolve_cli_folder("comfort"), ROOT / "examples" / "comfort")     # 沒有資料夾了，才查名稱

    def test_app_run_validates_and_starts_the_bare_folder(self):
        seen = {}

        async def fake_hub_main(apps, trace, port, as_json):
            seen["apps"] = list(apps)
            return 0

        with mock.patch.object(cli_main, "ensure_built", lambda *t: None), \
                mock.patch.object(cli_main, "_hub_main", fake_hub_main):
            a = type("A", (), {"dir": "comfort", "trace": "t", "json": False})()
            self.assertEqual(cli_main.cmd_app_run(a), 0)
        self.assertEqual(seen["apps"], [(self.tmp / "comfort").resolve()])   # 本地資料夾，不是 examples/comfort

    def test_app_test_and_pack_keep_the_public_name_lookup(self):
        # 公開版 find()：不帶斜線的名字只查來源（workspace → examples），現在資料夾不在來源裡就不選它；
        # 帶 `./` 的明確路徑才用資料夾本身。app test / app pack 共用 resolve_app，行為不動。
        self.assertEqual(plugin_sources.resolve_app("comfort"), ROOT / "examples" / "comfort")
        self.assertEqual(plugin_sources.resolve_app("./comfort"), (self.tmp / "comfort").resolve())
        self.assertIsNone(plugin_sources.resolve_app("good"))


if __name__ == "__main__":
    unittest.main()
