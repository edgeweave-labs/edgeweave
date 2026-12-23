"""正式場：上線、回到上一版、取代、權限確認、設定覆寫、故障隔離、重啟接回。裝置是假裝置（不是真機）。"""
import asyncio
import unittest

import contract
from hub.client import RpcError
from hub.perms import DENY
from tests.support import build
from tests.support_deploy import BAD_LUA, C6, REJECT_LUA, SHOW_LUA, SHOW_TOML, TICK_LUA, TOKEN, ProdEnv


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


def conforms(case, method, result):
    """回覆的欄位都在契約的 result 裡（工作台照契約接，不能多出沒寫的東西）。"""
    spec = contract.load()["capabilities"]["hub.deploy"]["methods"][method]["result"]
    extra = set(result) - set(spec)
    case.assertEqual(extra, set(), "%s 的回覆多了契約沒有的欄位" % method)
    for k, t in spec.items():
        if not t.endswith("?"):
            case.assertIn(k, result, "%s 的回覆少了 %s" % (method, k))


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")


class DeployAndRollbackTests(Base):
    def test_deploy_reads_back_the_screen_and_working_tree_changes_do_not_reach_it(self):
        async def go():
            async with ProdEnv() as env:
                v1 = env.repo.show_app("hello", "one")
                e1 = await env.add_node("e1")
                e2 = await env.add_node("e2")
                blank = (await env.shot("e2"))["sha256"]
                r = await env.deploy("hello", ["e1"])
                conforms(self, "deploy", r)
                self.assertTrue(r["ok"], r)
                d = r["deployment"]
                self.assertEqual((d["state"], d["version"]), ("running", v1))
                ev = d["targets"][0]["evidence"]
                live = await env.shot("e1")
                self.assertEqual(ev["sha256"], live["sha256"])                   # 讀回的畫面就是節點上現在的畫面
                self.assertEqual((ev["node_id"], ev["boot_id"]), ("0x%016x" % live["node_id"], live["boot_id"]))
                self.assertTrue(ev["sha256_verified"] and ev["identity_matches_pool"])
                self.assertFalse(ev["real_device"])                              # 假裝置：不是真機證據
                self.assertEqual(d["targets"][0]["kind"], "sim")
                self.assertTrue((env.state_path / ev["png"]).exists())
                self.assertEqual((await env.shot("e2"))["sha256"], blank)        # 沒選 e2：它的螢幕沒被碰
                # 工作目錄與新的 commit 都不影響線上
                env.repo.write("hello", lua=SHOW_LUA % ("DIRTY", "DIRTY"))
                env.repo.show_app("hello", "three")
                starts = len(env.events("app_start"))
                await asyncio.sleep(0.5)
                await env.settle()
                self.assertEqual(len(env.events("app_start")), starts)
                self.assertEqual((await env.shot("e1"))["sha256"], ev["sha256"])
                self.assertEqual((await env.status("hello"))["version"], v1)
        run(go())

    def test_second_version_replaces_and_rollback_brings_the_first_picture_back(self):
        async def go():
            async with ProdEnv() as env:
                v1 = env.repo.show_app("hello", "one")
                await env.add_node("e1")
                await env.deploy("hello", ["e1"])
                sha1 = (await env.shot("e1"))["sha256"]
                v2 = env.repo.show_app("hello", "two")
                r = await env.deploy("hello")                       # 沒給 nodes：維持原本的裝置、預設最新版
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["deployment"]["version"], v2)
                sha2 = (await env.shot("e1"))["sha256"]
                self.assertNotEqual(sha1, sha2)
                self.assertEqual(r["deployment"]["previous"], v1[:8])
                rb = await env.call("rollback", app="hello", wait=8.0)
                conforms(self, "rollback", rb)
                self.assertTrue(rb["ok"], rb)
                self.assertEqual(rb["deployment"]["version"], v1)
                self.assertEqual((await env.shot("e1"))["sha256"], sha1)      # 畫面變回去
                self.assertEqual([h["action"] for h in rb["deployment"]["history"]][:3], ["rollback", "deploy", "deploy"])
                # 再回一次＝回到剛剛那一版
                again = await env.call("rollback", app="hello", wait=8.0)
                self.assertEqual(again["deployment"]["version"], v2)
        run(go())

    def test_rollback_errors_are_plain(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                await env.add_node("e1")
                r = await env.call("rollback", app="hello")
                self.assertEqual((r["ok"], r["code"]), (False, "not_deployed"))
                await env.deploy("hello", ["e1"])
                r = await env.call("rollback", app="hello")
                self.assertEqual((r["ok"], r["code"]), (False, "no_previous"))
                self.assertIn("only one version was ever installed", r["message"])
                r = await env.call("rollback", app="hello", to="abc123")
                self.assertEqual(r["code"], "no_previous")
        run(go())

    def test_only_recent_versions_are_kept(self):
        async def go():
            async with ProdEnv(keep_versions=2, prune_min_age=0) as env:
                await env.add_node("e1")
                shas = []
                for w in ("one", "two", "three"):
                    shas.append(env.repo.show_app("hello", w))
                    r = await env.deploy("hello", ["e1"])
                    self.assertTrue(r["ok"], r)
                base = env.state_path / "versions" / "hello"
                self.assertEqual(sorted(p.name for p in base.iterdir()), sorted(shas[1:]))      # 最舊的被清掉
                r = await env.call("rollback", app="hello", to=shas[0][:8])
                self.assertEqual(r["code"], "no_previous")                                     # 已經不在保留的範圍內
                r = await env.call("rollback", app="hello", to=shas[1][:8], wait=8.0)
                self.assertTrue(r["ok"], r)
        run(go())

    def test_state_and_versions_methods(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                v2 = env.repo.show_app("hello", "two")
                await env.add_node("e1")
                v = await env.call("versions", app="hello")
                conforms(self, "versions", v)
                self.assertEqual([x["version"] for x in v["versions"]][0], v2)
                self.assertFalse(v["dirty"])
                self.assertIsNone(v.get("current"))
                await env.deploy("hello", ["e1"], version=v2)
                env.repo.write("hello", lua="-- dirty\n")
                v = await env.call("versions", app="hello")
                self.assertTrue(v["dirty"])
                self.assertEqual(v["current"], v2)
                self.assertTrue(v["versions"][0]["online"])
                bad = await env.call("versions", app="../etc")
                self.assertFalse(bad["ok"])
                c = await env.call("check", app="hello", nodes=["e1"])
                conforms(self, "check", c)
                self.assertTrue(any("not committed" in w for w in c["warnings"]))
                s = await env.call("status")
                conforms(self, "status", s)
        run(go())


class BlockedTests(Base):
    def test_a_device_that_does_not_fit_blocks_the_deploy_with_the_reason(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("touchy", "needs touch", toml=SHOW_TOML % "touchy" + '[needs.t]\nkind = "input.touch"\ncount = "all"\n',
                                lua=SHOW_LUA % ("x", "x"))
                await env.add_node("e1")                            # 電子紙沒有觸控
                await env.add_node("c1", C6)
                r = await env.deploy("touchy", ["e1"])
                conforms(self, "deploy", r)
                self.assertEqual((r["ok"], r["code"]), (False, "blocked"))
                self.assertIn("This device has no touch", " ".join(r["reasons"]))
                s = await env.call("status")
                conforms(self, "status", s)
                self.assertEqual(s["deployments"], [])            # 什麼都沒上線
                avail = {v["id"]: v for v in s["available"]}
                self.assertIn("touchy", avail)                   # 沒上線的照樣看得到
                self.assertTrue(avail["touchy"]["version"])
                self.assertIn("測試用的小專案", avail["touchy"]["summary"])
                self.assertEqual(env.events("app_start"), [])           # 什麼都沒啟動
                nodes = {n["name"]: n for n in r["check"]["nodes"]}
                self.assertFalse(nodes["e1"]["fits"])
                self.assertTrue(nodes["c1"]["fits"])
                ok = await env.deploy("touchy", ["c1"])
                self.assertTrue(ok["ok"], ok)
        run(go())

    def test_uncommitted_app_is_listed_without_a_version_and_leaves_available_once_deployed(self):
        async def go():
            async with ProdEnv() as env:
                v1 = env.repo.show_app("hello", "one")
                env.repo.write("wip", toml=SHOW_TOML % "wip", lua=SHOW_LUA % ("w", "w"))   # 寫了但還沒 commit
                s = await env.call("status")
                conforms(self, "status", s)
                avail = {v["id"]: v for v in s["available"]}
                self.assertEqual(avail["hello"]["version"], v1[:8])
                self.assertIsNone(avail["wip"]["version"])       # 還沒 commit：不能上線，但要看得到
                await env.add_node("e1")
                await env.deploy("hello", ["e1"])
                s2 = await env.call("status")
                ids = [v["id"] for v in s2["available"]]
                self.assertNotIn("hello", ids)                   # 上了線就離開未安裝區
                self.assertIn("wip", ids)
        run(go())

    def test_unknown_or_non_screen_devices_and_missing_capabilities(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                env.repo.commit("quota", "needs photos", toml=SHOW_TOML % "quota" + '[needs.u]\nkind = "photo.library"\n', lua=SHOW_LUA % ("q", "q"))
                await env.add_node("e1")
                await env.add_node("host", "host-services")
                r = await env.deploy("hello", ["ghost"])
                self.assertIn("never seen \"ghost\"", " ".join(r["reasons"]))
                r = await env.deploy("hello", ["host"])
                self.assertIn("host: This device has no screen", r["reasons"])
                self.assertEqual(r["code"], "blocked")
                r = await env.deploy("hello", [])
                self.assertIn("No device was chosen", " ".join(r["reasons"]))
                self.assertTrue((await env.deploy("quota", ["e1"]))["ok"])     # host 在線：照片資料夾借得到
                await env.nodes["host"].close()
                await env.settle()
                r = await env.deploy("hello", ["e1"], replace=True)
                r = await env.call("check", app="quota", nodes=["e1"])
                self.assertFalse(r["ok"])
                self.assertEqual(r["missing"][0]["kind"], "photo.library")
                self.assertIn("A required photo folder is missing", " ".join(r["reasons"]))
        run(go())

    def test_the_sentences_follow_the_lang_of_the_call(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                await env.add_node("e1")
                en = await env.call("check", app="hello", nodes=["ghost"])
                zh = await env.call("check", app="hello", nodes=["ghost"], lang="zh-TW")
                self.assertIn("Cannot install right now", en["message"])
                self.assertIn("現在不能安裝", zh["message"])
                self.assertIn("沒有看過「ghost」", " ".join(zh["reasons"]))
                self.assertNotRegex(en["message"] + " ".join(en["reasons"]), r"[\u4e00-\u9fff]")
                r = await env.call("rollback", app="hello", lang="zh-TW")
                self.assertEqual((r["ok"], r["code"]), (False, "not_deployed"))
                self.assertIn("還沒安裝過", r["message"])
                st = await env.call("status", lang="zh-TW")
                self.assertEqual(st["deployments"], [])
        run(go())

    def test_bad_app_version_and_missing_app(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                await env.add_node("e1")
                r = await env.deploy("hello", ["e1"], version="nope")
                self.assertEqual((r["ok"], r["code"]), (False, "bad_version"))
                r = await env.deploy("nothing", ["e1"])
                self.assertEqual((r["ok"], r["code"]), (False, "no_such_app"))
                env.repo.commit("wrongid", "id differs", toml=SHOW_TOML % "other", lua=SHOW_LUA % ("x", "x"))
                r = await env.deploy("wrongid", ["e1"])
                self.assertEqual(r["code"], "blocked")
                self.assertIn("id", r["message"])
                r = await env.deploy("../x", ["e1"])
                self.assertFalse(r["ok"])
        run(go())

    def test_denied_control_permission_refuses_every_call(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                await env.add_node("e1")
                env.hub.policy.set("control", DENY)
                for method, args in (("deploy", {"app": "hello", "nodes": ["e1"]}), ("status", {}), ("stop", {"app": "hello"})):
                    with self.assertRaises(RpcError) as cm:
                        await env.call(method, **args)
                    self.assertIn("permission_denied", str(cm.exception), method)
                with self.assertRaises(RpcError) as cm:
                    await env.call("deploy", app="hello", surprise=1)
                self.assertIn("bad_args", str(cm.exception))
        run(go())


class ConflictTests(Base):
    def test_one_device_capability_goes_to_one_app_unless_replace_is_given(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "AAA")
                env.repo.show_app("b", "BBB")
                await env.add_node("e1")
                await env.add_node("e2")
                self.assertTrue((await env.deploy("a", ["e1", "e2"]))["ok"])
                sha_a = (await env.shot("e1"))["sha256"]
                r = await env.deploy("b", ["e1"])
                conforms(self, "deploy", r)
                self.assertEqual((r["ok"], r["code"]), (False, "conflict"))
                self.assertEqual([(c["node"], c["cap"], c["used_by"]) for c in r["conflicts"]], [("e1", "screen", "a")])
                self.assertIn("screen of e1 is used by a right now", r["message"])
                self.assertEqual((await env.shot("e1"))["sha256"], sha_a)       # 什麼都沒變
                self.assertEqual(len(await env.status()), 1)
                n = {x["name"]: x for x in (await env.call("nodes"))["nodes"]}
                self.assertEqual(n["e1"]["used_by"], ["a"])
                self.assertEqual([c["used_by"] for c in n["e1"]["caps"] if c["id"] == "screen"], ["a"])
                r = await env.deploy("b", ["e1"], replace=True)
                self.assertTrue(r["ok"], r)
                self.assertNotEqual((await env.shot("e1"))["sha256"], sha_a)
                a = await env.status("a")
                self.assertEqual([t["node"] for t in a["targets"]], ["e2"])      # a 只剩 e2，還在跑
                self.assertEqual(a["state"], "running")
                self.assertEqual(a["history"][0]["action"], "displaced")
                self.assertEqual(len(env.events("deploy_displaced")), 1)
                # b 再佔 e2：a 沒有裝置了，停掉
                self.assertTrue((await env.deploy("b", ["e1", "e2"], replace=True))["ok"])
                self.assertEqual((await env.status("a"))["state"], "stopped")
        run(go())

    def test_two_apps_may_use_the_same_service_of_the_computer(self):
        both = SHOW_TOML + '[needs.actions]\nkind = "host.actions"\n'

        async def go():
            async with ProdEnv() as env:
                for app, word in (("a", "AAA"), ("b", "BBB")):
                    env.repo.show_app(app, word, toml=both % app)
                await env.add_node("host", "host-services")
                await env.add_node("e1")
                await env.add_node("e2")
                self.assertTrue((await env.deploy("a", ["e1"]))["ok"])
                r = await env.deploy("b", ["e2"])                                 # its own screen; the service answers them both
                self.assertEqual((r["ok"], r["check"]["conflicts"]), (True, []), r["message"])
                self.assertEqual({(await env.status(x))["state"] for x in "ab"}, {"running"})
                r = await env.deploy("b", ["e1"])                                 # the screen is still one app's
                self.assertEqual([(c["node"], c["cap"]) for c in r["conflicts"]], [("e1", "screen")])
        run(go())

    def test_redeploying_the_same_app_is_not_a_conflict_and_stopped_apps_release_their_devices(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "AAA")
                env.repo.show_app("b", "BBB")
                await env.add_node("e1")
                self.assertTrue((await env.deploy("a", ["e1"]))["ok"])
                env.repo.show_app("a", "AAA2")
                self.assertTrue((await env.deploy("a", ["e1"]))["ok"])
                r = await env.call("stop", app="a")
                conforms(self, "stop", r)
                self.assertEqual(r["deployment"]["state"], "stopped")
                self.assertTrue((await env.deploy("b", ["e1"]))["ok"])
                r = await env.call("retry", app="a")
                self.assertEqual((r["ok"], r["code"]), (False, "conflict"))     # a 想回來，但 b 已經在用
        run(go())


class PermissionTests(Base):
    def test_a_later_version_that_uses_a_new_category_needs_confirmation(self):
        async def go():
            async with ProdEnv() as env:
                v1 = env.repo.show_app("a", "one")
                await env.add_node("e1")
                r = await env.deploy("a", ["e1"])
                self.assertTrue(r["ok"], r)                                       # 第一次：列出、記錄，不用確認
                self.assertEqual(r["deployment"]["permissions"]["uses"], ["control"])
                self.assertEqual(r["check"]["permissions"]["first_time"], True)
                v2 = env.repo.commit("a", "now reads the temperature", toml=SHOW_TOML % "a" + '[needs.t]\nkind = "sense.temperature"\ncount = "one"\n',
                                     lua=SHOW_LUA % ("two", "two"))
                r = await env.deploy("a", ["e1"])
                self.assertEqual((r["ok"], r["code"]), (False, "needs_confirm"))
                self.assertEqual(r["needs_confirm"], ["read"])
                self.assertIn("read data", r["message"])
                self.assertEqual((await env.status("a"))["version"], v1)          # 沒確認就不換
                r = await env.deploy("a", ["e1"], confirm=["read"])
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["deployment"]["version"], v2)
                self.assertEqual(r["deployment"]["permissions"]["approved"], ["read", "control"])
                r = await env.call("rollback", app="a", wait=8.0)                # 回舊版不用再確認
                self.assertTrue(r["ok"], r)
                r = await env.deploy("a", ["e1"], version=v2)                    # 已經確認過的類別，之後不再問
                self.assertTrue(r["ok"], r)
        run(go())


SETTINGS_TOML = 'id = "%s"\nsummary = "有設定的"\n[settings]\ninterval = 15\nname = "x"\nflag = true\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'
SETTINGS_LUA = '''local weave = require "weave"
weave.log("interval=" .. tostring(weave.settings.interval) .. " name=" .. tostring(weave.settings.name))
local screens = weave.need("s")
for _, s in ipairs(screens) do
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "i" .. tostring(weave.settings.interval), tier = "small", color = "black" } } })
end
'''


class SettingsTests(Base):
    def last_log(self, env):
        logs = [e["msg"] for e in env.events("app_log", app="cfg")]
        return logs[-1] if logs else None

    def test_settings_are_overridden_without_a_new_version_and_survive_new_versions(self):
        async def go():
            async with ProdEnv() as env:
                v1 = env.repo.commit("cfg", "v1", toml=SETTINGS_TOML % "cfg", lua=SETTINGS_LUA)
                await env.add_node("e1")
                r = await env.deploy("cfg", ["e1"])
                self.assertTrue(r["ok"], r)
                self.assertEqual(self.last_log(env), "interval=15 name=x")
                sha_default = (await env.shot("e1"))["sha256"]
                r = await env.call("set_settings", app="cfg", values={"interval": 30})
                conforms(self, "set_settings", r)
                self.assertTrue(r["ok"], r)
                await env.settle()
                self.assertEqual(self.last_log(env), "interval=30 name=x")
                self.assertEqual(r["deployment"]["version"], v1)                  # 沒有產生新版本
                self.assertEqual(len(r["deployment"]["history"]), 1)
                self.assertEqual(r["deployment"]["settings"]["overrides"], {"interval": 30})
                self.assertEqual(r["deployment"]["settings"]["defaults"]["interval"], 15)
                self.assertNotEqual((await env.shot("e1"))["sha256"], sha_default)
                # 新版本：覆寫還在
                env.repo.commit("cfg", "v2", toml=SETTINGS_TOML % "cfg", lua=SETTINGS_LUA + "-- v2\n")
                self.assertTrue((await env.deploy("cfg", ["e1"]))["ok"])
                self.assertEqual(self.last_log(env), "interval=30 name=x")
                # 恢復預設
                r = await env.call("set_settings", app="cfg", reset=["interval"])
                self.assertEqual(r["deployment"]["settings"]["overrides"], {})
                await env.settle()
                self.assertEqual(self.last_log(env), "interval=15 name=x")
                # 一起上線時覆寫
                r = await env.deploy("cfg", ["e1"], settings={"name": "yy"}, version=v1)
                self.assertTrue(r["ok"], r)
                self.assertEqual(self.last_log(env), "interval=15 name=yy")
        run(go())

    def test_bad_settings_are_refused(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("cfg", "v1", toml=SETTINGS_TOML % "cfg", lua=SETTINGS_LUA)
                await env.add_node("e1")
                await env.deploy("cfg", ["e1"])
                for values in ({"nope": 1}, {"interval": "fast"}, {"flag": 1}, {"name": 3}):
                    r = await env.call("set_settings", app="cfg", values=values)
                    self.assertEqual((r["ok"], r["code"]), (False, "bad_settings"), values)
                r = await env.call("set_settings", app="cfg", reset=["nope"])
                self.assertEqual(r["code"], "bad_settings")
                r = await env.deploy("cfg", ["e1"], settings={"nope": 1})
                self.assertEqual(r["code"], "bad_settings")
                self.assertEqual((await env.status("cfg"))["settings"]["overrides"], {})
                r = await env.call("set_settings", app="ghost", values={"a": 1})
                self.assertEqual(r["code"], "not_deployed")
        run(go())


class FaultIsolationTests(Base):
    def test_repeated_errors_stop_only_that_app_keep_its_last_good_picture_and_never_restart(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("bad", "bad app", toml=SHOW_TOML % "bad", lua=BAD_LUA)
                env.repo.commit("good", "good app", toml=SHOW_TOML % "good", lua=TICK_LUA)
                await env.add_node("e1")
                await env.add_node("e2")
                self.assertTrue((await env.deploy("bad", ["e1"]))["ok"])
                self.assertTrue((await env.deploy("good", ["e2"], wait=0))["ok"])
                good_pic = (await env.shot("e1"))["sha256"]
                await env.tick(60)
                await env.tick(60)
                self.assertEqual((await env.status("bad"))["state"], "running")  # 兩次還不算（門檻 3）
                await env.tick(60)
                bad = await env.status("bad")
                self.assertEqual(bad["state"], "faulted")
                self.assertIn("3 errors in a row", bad["fault"]["reason"])
                self.assertTrue(all("boom" in e for e in bad["fault"]["errors"]))
                self.assertIn("fault", bad["headline"])
                self.assertEqual(bad["targets"][0]["state"], "faulted")
                self.assertEqual((await env.shot("e1"))["sha256"], good_pic)    # 畫面保留最後一張正確的
                # 沒有自動重啟：行程不在、之後再過多久也不會再起
                run_ = env.deployer.runs["bad"]
                self.assertIsNone(run_.host)
                starts = len(env.events("app_start", app="bad"))
                for _ in range(3):
                    await env.tick(60)
                self.assertEqual(len(env.events("app_start", app="bad")), starts)
                self.assertEqual((await env.status("bad"))["state"], "faulted")
                # 別的小專案完全不受影響
                good = await env.status("good")
                self.assertEqual(good["state"], "running")
                shown = [e for e in env.events("rpc_reply", method="show", caller="app:good") if e.get("ok")]
                self.assertGreaterEqual(len(shown), 5)
                # 人按 retry 才會再起（故障計數歸零）
                r = await env.call("retry", app="bad")
                conforms(self, "retry", r)
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["deployment"]["state"], "running")
                self.assertNotIn("fault", r["deployment"])
        run(go())

    def test_rejected_pictures_count_and_the_last_good_one_stays(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("rej", "rejecting app", toml=SHOW_TOML % "rej", lua=REJECT_LUA)
                await env.add_node("e1")
                self.assertTrue((await env.deploy("rej", ["e1"]))["ok"])
                good = (await env.shot("e1"))["sha256"]
                for _ in range(3):
                    await env.tick(60)
                st = await env.status("rej")
                self.assertEqual(st["state"], "faulted")
                self.assertIn("A picture was refused", st["fault"]["reason"])
                self.assertEqual((await env.shot("e1"))["sha256"], good)
        run(go())

    def test_a_good_picture_resets_the_streak(self):
        async def go():
            async with ProdEnv(fault_threshold=2) as env:
                flaky = '''local weave = require "weave"
local screens = weave.need("s")
local n = 0
weave.every(60, function()
  n = n + 1
  if n % 2 == 1 then error("odd") end
  for _, s in ipairs(screens) do
    s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "ok" .. n, tier = "small", color = "black" } } })
  end
end)
'''
                env.repo.commit("flaky", "flaky", toml=SHOW_TOML % "flaky", lua=flaky)
                await env.add_node("e1")
                self.assertTrue((await env.deploy("flaky", ["e1"], wait=0))["ok"])
                for _ in range(8):
                    await env.tick(60)
                self.assertEqual((await env.status("flaky"))["state"], "running")   # 錯一次、對一次：不是「連續」
        run(go())

    def test_a_load_error_faults_immediately(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("broken", "syntax error", toml=SHOW_TOML % "broken", lua="this is not lua (\n")
                await env.add_node("e1")
                r = await env.deploy("broken", ["e1"], wait=1.0)
                self.assertTrue(r["ok"], r)
                await env.settle()
                st = await env.status("broken")
                self.assertEqual(st["state"], "faulted")
                self.assertIn("while loading", st["fault"]["reason"])
        run(go())

    def test_a_killed_process_faults_that_app_only(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("good", "good", toml=SHOW_TOML % "good", lua=TICK_LUA)
                env.repo.show_app("victim", "v")
                await env.add_node("e1")
                await env.add_node("e2")
                self.assertTrue((await env.deploy("victim", ["e1"]))["ok"])
                self.assertTrue((await env.deploy("good", ["e2"], wait=0))["ok"])
                before = (await env.shot("e1"))["sha256"]
                env.deployer.runs["victim"].host.proc.kill()
                await env.wait_for(lambda: env.deployer.data["deployments"]["victim"]["state"] == "faulted")
                self.assertIn("process ended", (await env.status("victim"))["fault"]["reason"])
                self.assertEqual((await env.shot("e1"))["sha256"], before)
                await env.tick(60)
                self.assertEqual((await env.status("good"))["state"], "running")
        run(go())

    def test_stop_keeps_the_picture_and_retry_brings_the_app_back(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "one")
                await env.add_node("e1")
                await env.deploy("a", ["e1"])
                pic = (await env.shot("e1"))["sha256"]
                r = await env.call("stop", app="a")
                self.assertTrue(r["ok"], r)
                self.assertIsNone(env.deployer.runs.get("a"))
                self.assertEqual((await env.shot("e1"))["sha256"], pic)
                self.assertEqual((await env.status("a"))["state"], "stopped")
                r = await env.call("retry", app="a")
                self.assertEqual(r["deployment"]["state"], "running")
                self.assertEqual((await env.call("stop", app="ghost"))["code"], "not_deployed")
        run(go())


class RestartTests(Base):
    def test_everything_is_still_there_after_the_production_hub_restarts(self):
        async def go():
            async with ProdEnv() as env:
                v1 = env.repo.commit("cfg", "v1", toml=SETTINGS_TOML % "cfg", lua=SETTINGS_LUA)
                env.repo.show_app("keep", "kk")
                env.repo.commit("bad", "bad", toml=SHOW_TOML % "bad", lua=BAD_LUA)
                env.repo.show_app("old", "oo")
                await env.add_node("e1")
                await env.add_node("e2")
                await env.add_node("e3")
                await env.add_node("e4")
                self.assertTrue((await env.deploy("cfg", ["e1"], settings={"interval": 45}))["ok"])
                v2 = env.repo.commit("cfg", "v2", toml=SETTINGS_TOML % "cfg", lua=SETTINGS_LUA + "-- 2\n")
                self.assertTrue((await env.deploy("cfg", ["e1"]))["ok"])
                self.assertTrue((await env.deploy("keep", ["e2"]))["ok"])
                self.assertTrue((await env.deploy("bad", ["e3"]))["ok"])
                self.assertTrue((await env.deploy("old", ["e4"]))["ok"])
                await env.call("stop", app="old")
                for _ in range(3):
                    await env.tick(60)
                self.assertEqual((await env.status("bad"))["state"], "faulted")
                pic = {n: (await env.shot(n))["sha256"] for n in ("e1", "e2")}
                before = {d["app"]: d for d in await env.status()}
                state_file = env.state_path / "state.json"
                self.assertTrue(state_file.exists())

                await env.restart()                                   # 正式場重啟：行程全停、狀態留著
                self.assertEqual(set(env.deployer.data["deployments"]), {"cfg", "keep", "bad", "old"})
                for n in ("e1", "e2", "e3", "e4"):
                    await env.add_node(n)                             # 裝置重新連上來
                await env.wait_for(lambda: all(env.deployer.runs[a].host is not None for a in ("cfg", "keep")), 10)
                await env.settle()
                after = {d["app"]: d for d in await env.status()}
                for app in ("cfg", "keep", "bad", "old"):
                    self.assertEqual(after[app]["version"], before[app]["version"], app)
                    self.assertEqual([t["node"] for t in after[app]["targets"]], [t["node"] for t in before[app]["targets"]], app)
                    self.assertEqual(after[app]["settings"]["overrides"], before[app]["settings"]["overrides"], app)
                    self.assertEqual(after[app]["history"], before[app]["history"], app)
                self.assertEqual(after["cfg"]["version"], v2)
                self.assertEqual(after["cfg"]["settings"]["overrides"], {"interval": 45})
                self.assertEqual((after["cfg"]["state"], after["keep"]["state"]), ("running", "running"))
                self.assertEqual(after["bad"]["state"], "faulted")      # 故障的不會因為重啟就自己復活
                self.assertEqual(after["old"]["state"], "stopped")      # 停止的也不會
                self.assertIsNone(env.deployer.runs.get("bad"))        # 沒有被啟動
                self.assertIsNone(env.deployer.runs.get("old"))
                self.assertEqual({a: (await env.shot(n))["sha256"] for a, n in (("e1", "e1"), ("e2", "e2"))}, pic)  # 同一版、同設定：畫面一樣
                self.assertEqual(env.events("app_log", app="cfg")[-1]["msg"], "interval=45 name=x")
                self.assertEqual(len(env.events("deploy_resume")), 2)   # 只有「應該在跑」的（cfg、keep）被接回
                # 重啟之後一樣能回到上一版
                r = await env.call("rollback", app="cfg", wait=8.0)
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["deployment"]["version"], v1)
        run(go())

    def test_a_missing_version_folder_is_taken_from_git_again_and_a_missing_commit_is_a_fault(self):
        async def go():
            import shutil
            from tests.support_deploy import Repo
            async with ProdEnv() as env:
                env.repo.show_app("a", "one")
                await env.add_node("e1")
                await env.deploy("a", ["e1"])
                shutil.rmtree(env.state_path / "versions")                 # 版本資料夾被誤刪
                await env.restart()
                await env.add_node("e1")
                await env.wait_for(lambda: env.deployer.runs["a"].host is not None, 10)
                await env.settle()
                self.assertEqual((await env.status("a"))["state"], "running")
                # 連 commit 都不在了（換了一個沒有這個 commit 的 repo）：標為故障並說清楚，不會把整個 Hub 弄掛
                shutil.rmtree(env.state_path / "versions")
                env.repo_path = Repo(env.repo.root.parent / "other").root
                await env.restart()
                st = await env.status("a")
                self.assertEqual(st["state"], "faulted")
                self.assertIn("cannot be taken from git again", st["fault"]["reason"])
        run(go())


class NodeKindTests(Base):
    def test_sim_nodes_are_recognized_and_others_can_be_registered(self):
        async def go():
            from hub.client import Client
            async with ProdEnv() as env:
                await env.add_node("e1")
                plain = Client("plain", "x-board", [{"id": "screen", "kind": "display.scene", "data": {}, "methods": ["show", "snapshot"],
                                                     "spec": {"width": 20, "height": 20, "palette": ["white", "black"], "font_tiers": ["small"],
                                                              "max_elements": 4, "max_mask_bytes": 50, "refresh": "fast", "sleepy": False}}], TOKEN)
                await plain.connect("127.0.0.1", env.hub.port)
                env.extra_clients.append(plain)
                await env.settle()
                nodes = {n["name"]: n for n in (await env.call("nodes"))["nodes"]}
                self.assertEqual((nodes["e1"]["kind"], nodes["plain"]["kind"]), ("sim", "unknown"))
                self.assertEqual(nodes["e1"]["kind_label"], "simulated device")
                r = await env.call("register_node", node="plain", kind="fw-host")
                conforms(self, "register_node", r)
                self.assertTrue(r["ok"])
                nodes = {n["name"]: n for n in (await env.call("nodes"))["nodes"]}
                self.assertEqual(nodes["plain"]["kind"], "fw-host")
                self.assertFalse(nodes["plain"]["real_device"])
                self.assertIn("Linux build", nodes["plain"]["kind_label"])
                await env.call("register_node", node="plain", kind="device")
                plain_now = next(n for n in (await env.call("nodes"))["nodes"] if n["name"] == "plain")
                self.assertEqual((plain_now["kind"], plain_now["real_device"]), ("device", True))
                self.assertEqual((await env.call("register_node", node="e1", kind="device"))["code"], "bad_node")     # 假裝置不能冒充
                self.assertEqual((await env.call("register_node", node="plain", kind="quantum"))["code"], "bad_node")
        run(go())

if __name__ == "__main__":
    unittest.main()
