"""正式場上線的基礎零件：契約、版本取出（git）、狀態目錄、規劃（裝置符不符合、佔用、權限）。"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import contract
from hub import deployplan as P
from hub import deploysrc as SRC
from hub.apphost import load_app
from plugins import sources as plugin_sources
from hub.deploystate import SCHEMA, TRACE_KEEP_S, StateDir, StateError, StateLocked, default_state_dir
from tests.fake_device.node import FakeDevice
from tests.support import ROOT
from tests.support_deploy import C6, EPAPER, MONO, SHOW_LUA, SPECTRA6, SHOW_TOML, Repo


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-deploy-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)


class ContractTests(unittest.TestCase):
    def test_hub_deploy_is_a_contract_capability_with_the_documented_methods(self):
        c = contract.load()["capabilities"]["hub.deploy"]
        self.assertEqual(c["permission"], "control")
        self.assertEqual(sorted(c["methods"]), sorted(
            ["nodes", "versions", "check", "deploy", "rollback", "stop", "remove", "retry", "set_settings", "register_node", "status", "evidence",
             "schedule_get", "schedule_set", "schedule_clear", "draft_start", "drafts", "draft_token"]))
        for name in ("deploy", "rollback", "stop", "remove", "retry", "set_settings", "register_node", "schedule_set", "schedule_clear"):
            self.assertIn("message", c["methods"][name]["result"], name)
            self.assertIn("ok", c["methods"][name]["result"], name)

    def test_args_are_checked_by_the_contract(self):
        ck = contract.checker()
        m = contract.load()["capabilities"]["hub.deploy"]["methods"]
        ck.fields(m["deploy"]["args"], {"app": "x", "nodes": ["a", "b"], "replace": True, "settings": {"k": 1}})
        with self.assertRaises(ValueError):
            ck.fields(m["deploy"]["args"], {"nodes": ["a"]})                 # 缺 app
        with self.assertRaises(ValueError):
            ck.fields(m["deploy"]["args"], {"app": "x", "surprise": 1})      # 多出未定義的欄位


class SourceTests(TmpCase):
    """Every app is a git repository of its own (app.toml at the root); the examples are folders of the platform repository."""

    def setUp(self):
        super().setUp()
        self.repo = Repo(Path(self.tmp) / "ws")
        self.src = plugin_sources.workspace_source(self.repo.root)

    def loc(self, app):
        return self.src.loc_for(self.repo.root / app)

    def test_default_version_is_the_latest_commit_of_the_apps_own_repo(self):
        a1 = self.repo.show_app("a", "one")
        self.repo.show_app("b", "other")             # 別的小專案是別的 repo，不影響 a
        self.assertEqual(SRC.resolve(self.loc("a")), a1)
        a2 = self.repo.show_app("a", "two")
        self.assertEqual(SRC.resolve(self.loc("a")), a2)
        self.assertEqual(SRC.resolve(self.loc("a"), a1[:10]), a1)
        self.assertEqual([r["version"] for r in SRC.log(self.loc("a"))], [a2, a1])

    def test_bad_versions_and_names_are_refused_with_a_reason(self):
        self.repo.show_app("a", "one")
        for version in ("nope", "deadbeef", "--output=x", "HEAD;rm"):
            with self.assertRaises(SRC.SourceError):
                SRC.resolve(self.loc("a"), version)
        for bad in ("../x", "a/b", "", ".hidden", "a b"):
            with self.assertRaises(SRC.SourceError):
                SRC.check_app_name(bad)
        with self.assertRaises(SRC.SourceError) as cm:
            SRC.resolve(self.loc("missing"))
        self.assertIn("not found", str(cm.exception))

    def test_a_repo_without_a_commit_says_so(self):
        self.repo.write("a", toml=SHOW_TOML % "a", lua=SHOW_LUA % ("x", "x"))        # git init, nothing committed
        with self.assertRaises(SRC.SourceError) as cm:
            SRC.resolve(self.loc("a"))
        self.assertIn("has no commit yet", str(cm.exception))

    def test_an_app_folder_that_is_not_its_own_repo_is_refused(self):
        """A plain folder inside some other repository must not be versioned by that outer repository."""
        outer = Repo(Path(self.tmp) / "outer-ws")
        subprocess.run(["git", "-C", str(outer.root), "init", "-q"], check=True)
        (outer.root / "a").mkdir()
        (outer.root / "a" / "app.toml").write_text(SHOW_TOML % "a", encoding="utf-8")
        loc = plugin_sources.workspace_source(outer.root).loc_for(outer.root / "a")
        for fn in (lambda: SRC.resolve(loc), lambda: SRC.log(loc), lambda: SRC.dirty(loc)):
            with self.assertRaises(SRC.SourceError) as cm:
                fn()
            self.assertIn("is not a git repository", str(cm.exception))

    def test_examples_are_versioned_by_the_platform_repository(self):
        loc = plugin_sources.examples_source().locs()[0]
        self.assertEqual(loc.repo, plugin_sources.ROOT)
        self.assertEqual(loc.path, "examples/" + loc.app)
        sha = SRC.resolve(loc)
        self.assertTrue(SRC.log(loc))
        dest = Path(self.tmp) / "ex"
        SRC.extract(loc, sha, dest)
        self.assertTrue((dest / "app.toml").is_file())

    def test_extract_gives_the_commit_not_the_working_tree(self):
        v1 = self.repo.show_app("a", "one")
        dest = Path(self.tmp) / "out" / "a" / v1
        SRC.extract(self.loc("a"), v1, dest)
        (self.repo.root / "a" / "main.lua").write_text("-- 工作目錄亂改\n", encoding="utf-8")   # 沒 commit
        v2 = self.repo.show_app("a", "two")
        d2 = Path(self.tmp) / "out" / "a" / v2
        SRC.extract(self.loc("a"), v2, d2)
        self.assertIn("one", (dest / "main.lua").read_text(encoding="utf-8"))
        self.assertIn("two", (d2 / "main.lua").read_text(encoding="utf-8"))
        self.assertNotIn("工作目錄亂改", (dest / "main.lua").read_text(encoding="utf-8"))

    def test_extract_does_not_touch_the_working_tree_or_index(self):
        v1 = self.repo.show_app("a", "one")
        (self.repo.root / "a" / "main.lua").write_text("-- dirty\n", encoding="utf-8")
        before = self.repo.git("a", "status", "--porcelain")
        SRC.extract(self.loc("a"), v1, Path(self.tmp) / "x")
        self.assertEqual(self.repo.git("a", "status", "--porcelain"), before)
        self.assertEqual((self.repo.root / "a" / "main.lua").read_text(encoding="utf-8"), "-- dirty\n")
        self.assertTrue(SRC.dirty(self.loc("a")))

    def test_extract_skips_shots_fixtures_tests_and_is_idempotent(self):
        v = self.repo.commit("a", "with extras", toml=SHOW_TOML % "a", lua=SHOW_LUA % ("x", "x"),
                             extra={"shots/sim-1.png": "png", "fixtures/f.json": "{}", "design/d.json": "{}", "SPEC.md": "# spec",
                                    "tests/test_a.py": "x = 1\n", ".gitignore": ".vibe/\n"})
        dest = Path(self.tmp) / "o"
        SRC.extract(self.loc("a"), v, dest)
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["SPEC.md", "app.toml", "main.lua"])
        marker = dest / "marker"
        marker.write_text("m")
        SRC.extract(self.loc("a"), v, dest)           # 已經取出過：不動
        self.assertTrue(marker.exists())

    def test_extract_keeps_submodules_for_require(self):
        """app 用 require 載入的 ui/*.lua 要跟著上線；改了模組就是不同的版本內容。"""
        v1 = self.repo.commit("a", "mod one", toml=SHOW_TOML % "a", lua=SHOW_LUA % ("x", "x"),
                              extra={"ui/keys.lua": "return 1\n", "fn/home.lua": "return 2\n"})
        dest = Path(self.tmp) / "o"
        SRC.extract(self.loc("a"), v1, dest)
        self.assertEqual((dest / "ui" / "keys.lua").read_text(), "return 1\n")
        self.assertEqual((dest / "fn" / "home.lua").read_text(), "return 2\n")
        v2 = self.repo.commit("a", "mod two", extra={"ui/keys.lua": "return 11\n"})
        ids = SRC.content_ids(self.loc("a"), [v1, v2])
        self.assertNotEqual(ids[v1], ids[v2])

    def test_a_commit_that_only_changes_tests_is_the_same_content(self):
        v1 = self.repo.show_app("a", "one")
        v2 = self.repo.commit("a", "tests only", extra={"tests/test_a.py": "x = 1\n"})
        ids = SRC.content_ids(self.loc("a"), [v1, v2])
        self.assertEqual(ids[v1], ids[v2])

    def test_symlinks_in_a_version_are_refused(self):
        self.repo.show_app("a", "one")
        os.symlink("/etc/passwd", self.repo.root / "a" / "link")
        self.repo.git("a", "add", "-A")
        self.repo.git("a", "commit", "-q", "-m", "link")
        v = self.repo.git("a", "rev-parse", "HEAD")
        with self.assertRaises(SRC.SourceError) as cm:
            SRC.extract(self.loc("a"), v, Path(self.tmp) / "o")
        self.assertIn("symbolic link", str(cm.exception))
        self.assertFalse((Path(self.tmp) / "o").exists())


class StateTests(TmpCase):
    def test_roundtrip_is_atomic_and_private(self):
        s = StateDir(Path(self.tmp) / "st")
        d = s.load()
        self.assertEqual(d["deployments"], {})
        d["deployments"]["a"] = {"version": "x", "targets": ["n"]}
        s.save(d)
        self.assertEqual(StateDir(s.path).load()["deployments"]["a"]["targets"], ["n"])
        self.assertEqual(sorted(p.name for p in s.path.iterdir() if p.name.startswith("state")), ["state.json"])   # 沒有留下暫存檔
        self.assertEqual(oct(s.state_file.stat().st_mode & 0o777), "0o600")

    def test_corrupt_or_newer_state_is_an_error_not_a_silent_reset(self):
        s = StateDir(Path(self.tmp) / "st")
        s.state_file.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(StateError) as cm:
            s.load()
        self.assertIn("not rebuilt automatically", str(cm.exception))
        s.state_file.write_text(json.dumps({"schema": SCHEMA + 1}), encoding="utf-8")
        with self.assertRaises(StateError):
            s.load()
        self.assertTrue(s.state_file.exists())            # 沒被動過

    def test_one_hub_per_state_dir(self):
        a = StateDir(Path(self.tmp) / "st")
        a.lock()
        b = StateDir(Path(self.tmp) / "st")
        with self.assertRaises(StateLocked) as cm:
            b.lock()
        self.assertIn(str(os.getpid()), str(cm.exception))
        a.unlock()
        b.lock()
        b.unlock()

    def test_default_state_dir_is_outside_the_repo_and_overridable(self):
        old = os.environ.pop("EDGEWEAVE_STATE_DIR", None)
        try:
            d = default_state_dir()
            self.assertEqual(d, Path.home() / ".local" / "state" / "edgeweave")
            self.assertFalse(str(d).startswith(str(ROOT)))
            os.environ["EDGEWEAVE_STATE_DIR"] = "/var/tmp/elsewhere"
            self.assertEqual(default_state_dir(), Path("/var/tmp/elsewhere"))
        finally:
            os.environ.pop("EDGEWEAVE_STATE_DIR", None)
            if old is not None:
                os.environ["EDGEWEAVE_STATE_DIR"] = old

    def test_trace_logs_are_trimmed(self):
        s = StateDir(Path(self.tmp) / "st")
        now = time.time()
        old = s.path / "logs" / "trace-20260101-000000.jsonl"
        old.write_text("x")
        os.utime(old, (now - TRACE_KEEP_S - 60, now - TRACE_KEEP_S - 60))
        recent = []
        for i in range(12):
            p = s.path / "logs" / ("trace-20260102-00%02d00.jsonl" % i)
            p.write_text("x")
            recent.append(p)
        s.new_trace_path()
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in recent))


def known(board, name, online=True):
    n = FakeDevice(board, name, "t")
    from hub import ids
    return [P.Known(ids.node_id_for(name), name, board, c, online) for c in n.caps]


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.comfort = load_app(ROOT / "examples" / "comfort")
        self.photo_example = load_app(ROOT / "examples" / "photo-example")

    def test_count_all_binds_only_the_chosen_devices_but_count_one_may_borrow(self):
        caps = known(EPAPER, "e1") + known(C6, "c1") + known(MONO, "m1")
        pl = {i["name"]: i for i in P.plan(self.comfort, ["m1"], caps)}
        self.assertEqual([c.node_name for c in pl["screen"]["bound"]], ["m1"])            # 不會去搶別台的螢幕
        self.assertEqual([c.node_name for c in pl["buttons"]["bound"]], ["m1"])
        self.assertEqual([c.node_name for c in pl["temp"]["bound"]], ["e1"])              # m1 沒有溫度計：向池子借
        self.assertEqual([c.node_name for c in pl["temp"]["borrowed"]], ["e1"])
        pl = {i["name"]: i for i in P.plan(self.comfort, ["e1"], caps)}
        self.assertEqual([c.node_name for c in pl["temp"]["bound"]], ["e1"])              # 有自己的就用自己的
        self.assertEqual(pl["temp"]["borrowed"], [])

    def test_offline_nodes_count_only_when_they_are_targets(self):
        caps = known(EPAPER, "sleepy", online=False) + known(C6, "c1", online=False) + known(MONO, "m1")
        pl = {i["name"]: i for i in P.plan(self.comfort, ["sleepy"], caps)}
        self.assertEqual([c.node_name for c in pl["screen"]["bound"]], ["sleepy"])        # 睡覺的目標：用它上次宣告的能力
        self.assertEqual(pl["temp"]["bound"][0].node_name, "sleepy")
        self.assertTrue(all(c.node_name != "c1" for i in pl.values() for c in i["bound"]))   # 離線的非目標：不借

    def test_only_control_capabilities_are_claimed(self):
        caps = known(EPAPER, "e1")
        got = P.claims(P.plan(self.comfort, ["e1"], caps))
        self.assertEqual({(n, c) for n, c, _ in got}, {("e1", "screen")})                 # 溫度計、按鈕是讀數據，不獨佔
        got = P.claims(P.plan(self.photo_example, ["s1"], known(SPECTRA6, "s1") + known("host-services", "host")))
        self.assertEqual({(n, c) for n, c, _ in got}, {("s1", "screen"), ("s1", "sleep")})

    def test_a_service_of_the_computer_is_shared_whatever_its_permission_is(self):
        app = {"id": "x", "settings": {}, "summary": "", "tags": [], "needs": {
            "screen": {"kind": "display.scene", "count": "all", "optional": False, "where": {}},
            "actions": {"kind": "host.actions", "count": "one", "optional": False, "where": {}}}}
        pl = P.plan(app, ["e1"], known(EPAPER, "e1") + known("host-services", "host"))
        self.assertEqual({(c.node_name, c.id) for i in pl for c in i["bound"]}, {("e1", "screen"), ("host", "actions")})
        self.assertEqual({(n, c) for n, c, _ in P.claims(pl)}, {("e1", "screen")})        # "control" as well, but not an output of a device

    def test_node_fit_says_why_a_device_does_not_fit(self):
        caps = known(EPAPER, "e1") + known("host-services", "host") + known(MONO, "m1") + known(SPECTRA6, "s1")
        ok, why = P.node_fit(self.photo_example, "s1", caps)                 # a screen that accepts images
        self.assertTrue(ok, why)
        for name in ("e1", "m1"):                                            # the photo example's `where` (max_image_bytes) says which screens: the answer is the plan's, not main.lua's
            ok, why = P.node_fit(self.photo_example, name, caps)
            self.assertFalse(ok, name)
            self.assertEqual(why, ["This device's screen does not match (needs: max_image_bytes >= 1)"], name)
        ok, why = P.node_fit(self.photo_example, "host", caps)
        self.assertFalse(ok)
        self.assertEqual(why, ["This device has no screen"])
        ok, why = P.node_fit(self.comfort, "ghost", caps)
        self.assertEqual((ok, why), (False, ["This device has no screen"]))
        wide = {"id": "w", "needs": {"s": {"kind": "display.scene", "count": "all", "optional": False, "where": {"width": {"min": 300}}}},
                "settings": {}, "summary": "", "tags": []}
        ok, why = P.node_fit(wide, "e1", caps)
        self.assertFalse(ok)
        self.assertIn("screen does not match", why[0])
        self.assertIn("width >= 300", why[0])

    def test_a_device_with_nothing_useful_is_not_a_fit(self):
        caps = known(EPAPER, "e1")
        led = {"id": "l", "needs": {"x": {"kind": "actuator.led", "count": "one", "optional": False, "where": {}}},
               "settings": {}, "summary": "", "tags": []}
        ok, why = P.node_fit(led, "e1", caps)
        self.assertEqual((ok, why), (False, ["This device has no capability this app can use"]))

    def test_missing_required_capability_is_reported_for_the_whole_pool(self):
        caps = known(EPAPER, "e1")                       # 沒有 host：沒人提供 photo.library
        miss = P.missing_needs(P.plan(self.photo_example, ["e1"], caps))
        self.assertEqual([m["kind"] for m in miss], ["photo.library"])
        self.assertIn("photo folder", miss[0]["reason"])
        self.assertEqual(P.missing_needs(P.plan(self.photo_example, ["e1"], caps + known("host-services", "host"))), [])

    def test_permission_categories_come_from_the_contract(self):
        self.assertEqual(P.perms_used(self.comfort), ["read", "control"])
        self.assertEqual(P.perms_used(self.photo_example), ["read", "control"])
        self.assertEqual(P.perm_labels()["capture"], "microphone and camera")


if __name__ == "__main__":
    unittest.main()
