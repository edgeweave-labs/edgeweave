"""正式場上線的基礎零件：契約、版本取出（git）、狀態目錄、規劃（裝置符不符合、佔用、權限）。"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import contract
from hub import deployplan as P
from hub import deploysrc as SRC
from hub.apphost import load_app
from hub.deploystate import SCHEMA, StateDir, StateError, StateLocked, default_state_dir
from sim.node import SimNode
from tests.support import ROOT
from tests.support_deploy import C6, EPAPER, MONO, SHOW_LUA, SHOW_TOML, Repo


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-deploy-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)


class ContractTests(unittest.TestCase):
    def test_hub_deploy_is_a_contract_capability_with_the_documented_methods(self):
        c = contract.load()["capabilities"]["hub.deploy"]
        self.assertEqual(c["permission"], "control")
        self.assertEqual(sorted(c["methods"]), sorted(
            ["nodes", "versions", "check", "deploy", "rollback", "stop", "retry", "set_settings", "register_node", "status", "evidence",
             "schedule_get", "schedule_set", "schedule_clear"]))
        for name in ("deploy", "rollback", "stop", "retry", "set_settings", "register_node", "schedule_set", "schedule_clear"):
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
    def setUp(self):
        super().setUp()
        self.repo = Repo(Path(self.tmp) / "repo")

    def test_default_version_is_the_latest_commit_that_touched_the_app(self):
        a1 = self.repo.show_app("a", "one")
        self.repo.show_app("b", "other")             # 別的小專案的 commit 不算 a 的新版本
        self.assertEqual(SRC.resolve(self.repo.root, "a"), a1)
        a2 = self.repo.show_app("a", "two")
        self.assertEqual(SRC.resolve(self.repo.root, "a"), a2)
        self.assertEqual(SRC.resolve(self.repo.root, "a", a1[:10]), a1)
        self.assertEqual([r["version"] for r in SRC.log(self.repo.root, "a")], [a2, a1])

    def test_bad_versions_and_names_are_refused_with_a_reason(self):
        self.repo.show_app("a", "one")
        for args in (("nope",), ("a", "deadbeef"), ("a", "--output=x"), ("a", "HEAD;rm")):
            with self.assertRaises(SRC.SourceError):
                SRC.resolve(self.repo.root, *args)
        for bad in ("../x", "a/b", "", ".hidden", "a b"):
            with self.assertRaises(SRC.SourceError):
                SRC.check_app_name(bad)
        with self.assertRaises(SRC.SourceError) as cm:
            SRC.resolve(self.repo.root, "missing")
        self.assertIn("還沒有任何 commit", str(cm.exception))

    def test_extract_gives_the_commit_not_the_working_tree(self):
        v1 = self.repo.show_app("a", "one")
        dest = Path(self.tmp) / "out" / "a" / v1
        SRC.extract(self.repo.root, "a", v1, dest)
        (self.repo.root / "apps" / "a" / "main.lua").write_text("-- 工作目錄亂改\n", encoding="utf-8")   # 沒 commit
        v2 = self.repo.show_app("a", "two")
        d2 = Path(self.tmp) / "out" / "a" / v2
        SRC.extract(self.repo.root, "a", v2, d2)
        self.assertIn("one", (dest / "main.lua").read_text(encoding="utf-8"))
        self.assertIn("two", (d2 / "main.lua").read_text(encoding="utf-8"))
        self.assertNotIn("工作目錄亂改", (dest / "main.lua").read_text(encoding="utf-8"))

    def test_extract_does_not_touch_the_working_tree_or_index(self):
        v1 = self.repo.show_app("a", "one")
        (self.repo.root / "apps" / "a" / "main.lua").write_text("-- dirty\n", encoding="utf-8")
        before = self.repo.git("status", "--porcelain")
        SRC.extract(self.repo.root, "a", v1, Path(self.tmp) / "x")
        self.assertEqual(self.repo.git("status", "--porcelain"), before)
        self.assertEqual((self.repo.root / "apps" / "a" / "main.lua").read_text(encoding="utf-8"), "-- dirty\n")
        self.assertTrue(SRC.dirty(self.repo.root, "a"))

    def test_extract_skips_shots_fixtures_and_is_idempotent(self):
        v = self.repo.commit("a", "with extras", toml=SHOW_TOML % "a", lua=SHOW_LUA % ("x", "x"),
                             extra={"shots/sim-1.png": "png", "fixtures/f.json": "{}", "design/d.json": "{}", "SPEC.md": "# spec"})
        dest = Path(self.tmp) / "o"
        SRC.extract(self.repo.root, "a", v, dest)
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["SPEC.md", "app.toml", "main.lua"])
        marker = dest / "marker"
        marker.write_text("m")
        SRC.extract(self.repo.root, "a", v, dest)           # 已經取出過：不動
        self.assertTrue(marker.exists())

    def test_extract_keeps_submodules_for_require(self):
        """app 用 require 載入的 ui/*.lua 要跟著上線；改了模組就是不同的版本內容。"""
        v1 = self.repo.commit("a", "mod one", toml=SHOW_TOML % "a", lua=SHOW_LUA % ("x", "x"),
                              extra={"ui/keys.lua": "return 1\n", "fn/home.lua": "return 2\n"})
        dest = Path(self.tmp) / "o"
        SRC.extract(self.repo.root, "a", v1, dest)
        self.assertEqual((dest / "ui" / "keys.lua").read_text(), "return 1\n")
        self.assertEqual((dest / "fn" / "home.lua").read_text(), "return 2\n")
        v2 = self.repo.commit("a", "mod two", extra={"ui/keys.lua": "return 11\n"})
        ids = SRC.content_ids(self.repo.root, "a", [v1, v2])
        self.assertNotEqual(ids[v1], ids[v2])

    def test_symlinks_in_a_version_are_refused(self):
        self.repo.show_app("a", "one")
        os.symlink("/etc/passwd", self.repo.root / "apps" / "a" / "link")
        self.repo.git("add", "-A")
        self.repo.git("commit", "-q", "-m", "link")
        v = self.repo.git("rev-parse", "HEAD")
        with self.assertRaises(SRC.SourceError) as cm:
            SRC.extract(self.repo.root, "a", v, Path(self.tmp) / "o")
        self.assertIn("符號連結", str(cm.exception))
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
        self.assertIn("不會自動重建", str(cm.exception))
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
        for i in range(12):
            (s.path / "logs" / ("trace-2026010%02d-000000.jsonl" % i)).write_text("x")
        s.new_trace_path()
        self.assertLessEqual(len(list((s.path / "logs").glob("trace-*.jsonl"))), 7)


def known(board, name, online=True):
    n = SimNode(board, name, "t")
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
        got = P.claims(P.plan(self.photo_example, ["e1"], caps + known("host-services", "host")))
        self.assertEqual({(n, c) for n, c, _ in got}, {("e1", "screen"), ("e1", "sleep")})

    def test_node_fit_says_why_a_device_does_not_fit(self):
        caps = known(EPAPER, "e1") + known("host-services", "host") + known(MONO, "m1")
        ok, why = P.node_fit(self.photo_example, "e1", caps)
        self.assertTrue(ok, why)
        ok, why = P.node_fit(self.photo_example, "host", caps)
        self.assertFalse(ok)
        self.assertEqual(why, ["這台沒有螢幕"])
        ok, why = P.node_fit(self.comfort, "ghost", caps)
        self.assertEqual((ok, why), (False, ["這台沒有螢幕"]))
        wide = {"id": "w", "needs": {"s": {"kind": "display.scene", "count": "all", "optional": False, "where": {"width": {"min": 300}}}},
                "settings": {}, "summary": "", "tags": []}
        ok, why = P.node_fit(wide, "e1", caps)
        self.assertFalse(ok)
        self.assertIn("螢幕規格不符", why[0])
        self.assertIn("width ≥ 300", why[0])

    def test_a_device_with_nothing_useful_is_not_a_fit(self):
        caps = known(EPAPER, "e1")
        led = {"id": "l", "needs": {"x": {"kind": "actuator.led", "count": "one", "optional": False, "where": {}}},
               "settings": {}, "summary": "", "tags": []}
        ok, why = P.node_fit(led, "e1", caps)
        self.assertEqual((ok, why), (False, ["這台沒有這個小專案用得到的能力"]))

    def test_missing_required_capability_is_reported_for_the_whole_pool(self):
        caps = known(EPAPER, "e1")                       # 沒有 host：沒人提供 photo.library
        miss = P.missing_needs(P.plan(self.photo_example, ["e1"], caps))
        self.assertEqual([m["kind"] for m in miss], ["photo.library"])
        self.assertIn("照片資料夾", miss[0]["reason"])
        self.assertEqual(P.missing_needs(P.plan(self.photo_example, ["e1"], caps + known("host-services", "host"))), [])

    def test_permission_categories_come_from_the_contract(self):
        self.assertEqual(P.perms_used(self.comfort), ["read", "control"])
        self.assertEqual(P.perms_used(self.photo_example), ["read", "control"])
        self.assertEqual(P.perm_labels()["capture"], "麥克風與相機")


if __name__ == "__main__":
    unittest.main()
