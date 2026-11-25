"""vibe 引擎：一句話 → 設計稿 → 寫 → 模擬場讀回驗證 → 自動修正 → 版本／回到上一版。全程用假 agent（tests/fake_vibe_agent.py），不呼叫模型。"""
import asyncio
import json
import os
import subprocess
import unittest
from pathlib import Path

from PIL import Image

from tests.support_vibe import (LUA_BAD, LUA_CRASH, VibeEnv, app_toml, copy_name, lua_ok, make_workspace)

CE, CC = copy_name("countdown", "phys-epaper"), copy_name("countdown", "phys-c6")      # the trial devices of the app countdown
from tests.support_async import asynctest as _unused  # noqa: F401
from vibe import store
from vibe.engine import EngineError


def run(coro_fn):
    def wrapper(self):
        async def go():
            async with VibeEnv(self, **getattr(self, "limits", {})) as env:
                await asyncio.wait_for(coro_fn(self, env), 120)
        asyncio.run(go())
    wrapper.__name__ = coro_fn.__name__
    return wrapper


def kinds(p, kind):
    return [e for e in p.store.chat if e["kind"] == kind]


def steps(p, sk):
    return [e for e in p.store.chat if e["kind"] == "step" and e.get("sk") == sk]


def px(path):
    return Image.open(path).convert("RGB").tobytes()


async def make(env, sentence="做一個倒數計時器", name="countdown"):
    env.engine._unique_name = lambda t: asyncio.sleep(0, name)
    await env.engine.create(sentence)
    return env.engine.proj(name)


def good(name, value=12, summary="倒數計時器"):
    return [{"write": "app.toml", "content": app_toml(name, summary)}, {"write": "main.lua", "content": lua_ok(value)},
            {"weave": ["vibe", "check"]}, {"result": "好了：倒數 %s 天" % value}]


class EngineFlowTests(unittest.TestCase):
    @run
    async def test_designs_then_choice_then_version_with_readback_thumbnails(self, env):
        """驗收 1：先交設計稿、停下來等；選一個之後才寫；兩塊螢幕都有畫面、版本有縮圖、commit 訊息是那句話。"""
        mock = {"background": "white", "elements": [{"kind": "text", "x": 4, "y": 4, "text": "12 DAYS", "tier": "large", "color": "black"}]}
        env.script(
            [{"write": "design/a.json", "content": json.dumps(mock)},
             {"weave": ["mock", "waveshare-esp32-s3-epaper-1.54g", "countdown/design/a.json", "-o", "out/vibe/countdown/a-epaper.png"]},
             {"weave": ["mock", "waveshare-esp32-c6-touch-lcd-1.83", "countdown/design/a.json", "-o", "out/vibe/countdown/a-c6.png"]},
             {"weave": ["vibe", "title", "倒數計時器"]},
             {"weave": ["vibe", "designs", "--option", "大數字", "只有數字", "out/vibe/countdown/a-epaper.png,out/vibe/countdown/a-c6.png",
                        "--option", "小數字", "加一行日期", "out/vibe/countdown/a-epaper.png"]},
             {"result": "我畫了兩個設計，選一個吧"}],
            good("countdown"))
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "waiting")
        d = kinds(p, "designs")[0]
        self.assertEqual([o["title"] for o in d["options"]], ["大數字", "小數字"])
        self.assertEqual(len(d["options"][0]["files"]), 2)
        for f in d["options"][0]["files"]:
            self.assertTrue((p.store.dir / f).is_file())
        self.assertEqual(p.store.meta["title"], "倒數計時器")
        self.assertEqual(p.store.versions, [], "設計稿這一輪不該做出版本，也不該動 git")
        self.assertEqual(env.git("log", "--oneline").count("\n"), 1)
        # 選第一個
        await env.engine.say("countdown", "選第 1 個設計：大數字", {"kind": "design", "entry": d["id"], "index": 0})
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        self.assertEqual(p.store.patch(d["id"], chosen=0)["chosen"], 0)
        self.assertEqual(len(p.store.versions), 1)
        v = p.store.versions[0]
        self.assertTrue(v["ok"])
        self.assertEqual(sorted(t["node"] for t in v["thumbs"]), sorted([CC, CE]))
        for t in v["thumbs"]:
            self.assertTrue((p.store.dir / t["file"]).is_file())
        self.assertEqual(env.git("log", "-1", "--format=%s"), "選第 1 個設計：大數字\n")
        self.assertEqual(set(env.git("show", "--name-only", "--format=", "HEAD").split()), {"app.toml", "main.lua", "design/a.json"})
        self.assertEqual(env.git("status", "--porcelain"), "", "小專案的 repo 要是乾淨的（.vibe 不進 git）")
        res = kinds(p, "result")[-1]
        self.assertEqual((res["status"], res["calls"], res["turns"] > 0, res["cost_usd"]), ("ok", 1, True, 0.0123))
        self.assertEqual(res["tokens"]["out"], 20)

    @run
    async def test_each_screen_really_shows_it_and_other_projects_are_isolated(self, env):
        """驗收：每個小專案有自己的草稿和自己的模擬裝置（同型號再建一台，一個螢幕同時只屬於一個 App），彼此的畫面不會蓋掉。"""
        env.script(good("countdown", 12))
        a = await make(env)
        await env.wait_idle("countdown")
        env.script(good("second", 99), app="second")
        b = await make(env, "做另一個", "second")
        await env.wait_idle("second")
        da, db = await env.engine.draft_of("countdown"), await env.engine.draft_of("second")
        self.assertEqual(sorted(da["targets"]), sorted([CC, CE]), "copies of the two registered devices")
        self.assertEqual(sorted(db["targets"]), sorted([copy_name("second", "phys-c6"), copy_name("second", "phys-epaper")]))
        self.assertTrue(set(da["targets"]).isdisjoint(db["targets"]), "each app has devices of its own")
        sims = env.stack.deployer.data["sims"]
        self.assertEqual({sims[n]["owner"] for n in da["targets"]}, {"countdown"})
        self.assertEqual(sorted(sims), sorted(da["targets"] + db["targets"]), "the Hub keeps every copy; there is no fleet device")
        shots_a = {t["node"]: px(a.store.dir / t["file"]) for t in a.store.versions[-1]["thumbs"]}
        shots_b = {t["node"]: px(b.store.dir / t["file"]) for t in b.store.versions[-1]["thumbs"]}
        self.assertEqual(set(shots_a), {CC, CE})
        self.assertEqual(set(shots_b), set(db["targets"]))
        for na, nb in zip(sorted(shots_a), sorted(shots_b)):
            self.assertNotEqual(shots_a[na], shots_b[nb], "兩個小專案畫的數字不同，畫面一定不同")
        # 即時讀回（不是縮圖）：A 的複製品現在還是 12
        n = env.stack.deployer.fleet.nodes[CE]
        snap = await env.client.rpc(n.client.node_id, "screen", "snapshot", {})
        self.assertEqual(len(set(snap["pixels"])) > 1, True)
        self.assertEqual(len(env.git("log", "--oneline").splitlines()), 2)

    @run
    async def test_one_sentence_change_makes_a_new_version_and_undo_restores_old_pixels(self, env):
        """驗收 2、3：一句話改 → 畫面改變多一個版本；回到上一版 → 畫面變回去（新增一個版本，歷史不改寫）。"""
        env.script(good("countdown", 12), [{"write": "main.lua", "content": lua_ok(34)}, {"weave": ["vibe", "check"]}, {"result": "改成 34 了"}])
        p = await make(env)
        await env.wait_idle("countdown")
        await env.engine.say("countdown", "數字改成 34")
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        v1, v2 = p.store.versions
        self.assertEqual((v1["n"], v2["n"]), (1, 2))
        for t1, t2 in zip(sorted(v1["thumbs"], key=lambda t: t["node"]), sorted(v2["thumbs"], key=lambda t: t["node"])):
            self.assertNotEqual(px(p.store.dir / t1["file"]), px(p.store.dir / t2["file"]))
        self.assertIn("34", (p.store.app_dir / "main.lua").read_text())
        before_log = env.git("log", "--format=%H").split()
        await env.engine.say("countdown", "回到上一版")
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        v3 = p.store.versions[-1]
        self.assertEqual((v3["n"], v3["reverted_from"], v3["ok"]), (3, 1, True))
        self.assertIn("12", (p.store.app_dir / "main.lua").read_text())
        for t1, t3 in zip(sorted(v1["thumbs"], key=lambda t: t["node"]), sorted(v3["thumbs"], key=lambda t: t["node"])):
            self.assertEqual(px(p.store.dir / t1["file"]), px(p.store.dir / t3["file"]), "回到上一版之後讀回的畫面要和第 1 版一樣")
        self.assertEqual(env.git("log", "--format=%H").split()[1:], before_log, "歷史沒有被改寫，只多一個 commit")
        # 沒有叫 agent（只有 2 次呼叫）
        self.assertEqual(int((env.root / "out/vibe/countdown/fake-count").read_text()), 2)
        # 再按一次「回到上一版」：目前內容來自第 1 版，前面沒有更早的了
        with self.assertRaises(EngineError):
            await env.engine.say("countdown", "回到上一版")

    @run
    async def test_rejected_screen_is_fixed_automatically_once(self, env):
        """驗收 5：第一次產生的畫面被拒絕 → 工作台自己讀回發現 → 把原因交回 agent → 修一次後成功。"""
        env.script(
            [{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": LUA_BAD},
             {"result": "做好了（agent 自己說成功，但其實畫面超出邊界）"}],        # 沒有自己跑 check：工作台不採信
            [{"write": "main.lua", "content": lua_ok(7)}, {"weave": ["vibe", "check"]}, {"result": "修好了"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        res = kinds(p, "result")[-1]
        self.assertEqual((res["status"], res["attempts"], res["calls"]), ("ok", 1, 2))
        self.assertEqual(res["cost_usd"], 0.0246, "兩次呼叫各 0.0123；agent 輸出的是 session 累計值，要減掉上一次的")
        bad = [e for e in steps(p, "sim") if e["lvl"] == "error"]
        self.assertTrue(any("超出螢幕邊界" in e["text"] for e in bad), [e["text"] for e in bad])
        self.assertTrue(any("自動修正" in e["text"] for e in steps(p, "fix")))
        prompt2 = (env.root / "out/vibe/countdown/fake-prompt-1.txt").read_text()
        self.assertIn("沒通過", prompt2)
        self.assertIn("超出螢幕邊界", prompt2)
        self.assertIn("--resume", prompt2, "修正要接續同一個 session")
        self.assertNotIn("--resume", (env.root / "out/vibe/countdown/fake-prompt-0.txt").read_text())
        self.assertEqual(len(p.store.versions), 1)
        self.assertTrue(p.store.versions[0]["ok"])
        self.assertTrue(any(f.name.startswith("rejected-") for f in (env.root / "out/vibe/countdown/shots").iterdir()), "要留下被拒絕畫面的輪廓圖給 agent 看")

    @run
    async def test_gives_up_after_the_limit_and_says_where_it_is_stuck(self, env):
        """驗收 5：超過上限就停下，說明卡在哪；版本標成沒成功，不蓋掉使用者的內容。"""
        bad = [{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": LUA_BAD}, {"result": "試了"}]
        env.script(bad, [{"write": "main.lua", "content": LUA_BAD + "-- 2\n"}, {"result": "再試"}], [{"write": "main.lua", "content": LUA_BAD + "-- 3\n"}, {"result": "再再試"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "failed")
        res = kinds(p, "result")[-1]
        self.assertEqual((res["status"], res["calls"], res["attempts"]), ("failed", 3, 3))
        self.assertIn("自動修正了 2 次還是不行", res["text"])
        self.assertIn("超出螢幕邊界", res["text"])
        self.assertEqual([v["ok"] for v in p.store.versions], [False])
        self.assertTrue(p.store.versions[0]["problems"])

    @run
    async def test_app_that_crashes_on_load_is_a_failed_round(self, env):
        env.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": LUA_CRASH}, {"result": "好了"}],
                   [{"write": "main.lua", "content": lua_ok(5)}, {"result": "改好了"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        errs = [e["text"] for e in steps(p, "sim") if e["lvl"] == "error"]
        self.assertTrue(any("boom on purpose" in t or "沒有跑起來" in t for t in errs), errs)

    @run
    async def test_writes_outside_the_app_are_reverted_and_fail_the_round(self, env):
        """驗收 4（後備檢查）：越界的變動自動還原，這一輪標為失敗，這個小專案以外沒有變動（別的小專案、工作區最上層）。"""
        env.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(1)},
                    {"write_abs": "neighbour/main.lua", "content": "# hacked\n"}, {"write_abs": "neighbour/new_file.py", "content": "x"},
                    {"write_abs": "stray.txt", "content": "x"}, {"write_abs": "stray-dir/x.txt", "content": "x"},
                    {"result": "好了"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "failed")
        self.assertEqual((env.root / "neighbour/main.lua").read_text(), "-- other app\n")
        for gone in ("neighbour/new_file.py", "stray.txt", "stray-dir"):
            self.assertFalse((env.root / gone).exists(), gone)
        res = kinds(p, "result")[-1]
        self.assertEqual(res["status"], "failed")
        self.assertIn("越界", res["text"])
        self.assertTrue(steps(p, "blocked"))
        self.assertEqual(p.store.versions, [], "越界的一輪不做版本")
        self.assertEqual(env.git("status", "--porcelain", app="neighbour"), "")

    @run
    async def test_something_the_platform_cannot_do_becomes_a_todo_not_a_change(self, env):
        """驗收 4：平台做不到 → 明確說做不到與原因、記成待辦；這個小專案以外沒有任何變動。"""
        env.script([{"weave": ["vibe", "needs", "音訊輸出（audio.tone 要有提供者）", "--why", "目前沒有任何節點提供聲音能力"]},
                    {"result": "做不到：現在沒有任何裝置提供聲音，要平台先支援音訊輸出。"}])
        p = await make(env, "播放音樂", "music")
        self.assertEqual(await env.wait_idle("music"), "needs_platform")
        self.assertEqual(p.store.versions, [])
        n = kinds(p, "needs")[0]
        self.assertIn("音訊輸出", n["what"])
        self.assertEqual(env.engine.needs_all()[0]["app"], "music")
        self.assertIn("做不到", kinds(p, "reply")[0]["text"])
        self.assertEqual(env.git("status", "--porcelain", app="music"), "")
        self.assertEqual(env.git("status", "--porcelain", app="neighbour"), "")

    @run
    async def test_agent_error_is_reported_verbatim_not_worked_around(self, env):
        env.script([{"error": "Invalid API key · Please run /login"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "failed")
        self.assertEqual(kinds(p, "error_raw")[0]["text"], "Invalid API key · Please run /login")
        self.assertIn("agent 沒有做完", kinds(p, "result")[-1]["text"])
        self.assertEqual(int((env.root / "out/vibe/countdown/fake-count").read_text()), 1, "不重試、不換路線")

    @run
    async def test_blocked_tool_calls_are_visible(self, env):
        env.script([{"denied": "vibe 權限：只能寫 countdown/ 裡的檔案，不能寫 /etc/x"}, {"write": "app.toml", "content": app_toml("countdown")},
                    {"write": "main.lua", "content": lua_ok(3)}, {"result": "好了"}])
        p = await make(env)
        await env.wait_idle("countdown")
        b = steps(p, "blocked")
        self.assertEqual(len(b), 1)
        self.assertIn("被擋下", b[0]["text"])


class EngineDraftTests(unittest.TestCase):
    @run
    async def test_opening_the_page_while_a_round_starts_shares_one_draft(self, env):
        """一輪開始和使用者打開頁面同時要草稿：只能有一個、一組模擬裝置（不會建出多的）。"""
        env.script(good("countdown"))
        p = await make(env)
        drafts = await asyncio.gather(*[env.engine.ensure_draft("countdown", restart=False) for _ in range(4)])
        self.assertEqual(len({tuple(d["targets"]) for d in drafts}), 1)
        await env.wait_idle("countdown")
        self.assertEqual([d["app"] for d in env.stack.deployer.drafts.views()], ["countdown"])
        self.assertEqual(sorted(env.stack.deployer.data["sims"]), sorted([CC, CE]), "two copies, made once")

    @run
    async def test_the_agent_gets_a_scoped_hub_file_for_the_round_and_it_is_gone_after(self, env):
        env.script(good("countdown"))
        p = await make(env)
        await env.wait_idle("countdown")
        self.assertFalse((env.root / "out" / "vibe" / "countdown" / "hub.json").exists(), "the credential is removed when the round ends")
        self.assertEqual(env.stack.hub.scopes, {}, "and taken back in the Hub")
        self.assertEqual(env.stack.hub.trace.find("scope_denied"), [], "the agent and the judge needed nothing outside the credential")

    @run
    async def test_design_files_alone_do_not_make_a_version(self, env):
        """只交了設計稿（design/ 裡的檔案）、沒有動 app.toml／main.lua：不做版本，也不跑驗證。"""
        env.script([{"write": "design/a.json", "content": "{}"}, {"result": "只是想一想"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        self.assertEqual(p.store.versions, [])
        self.assertEqual(kinds(p, "result")[-1]["status"], "answered")
        self.assertEqual(env.git("log", "--oneline").count("\n"), 1)

    @run
    async def test_unversioned_changes_from_a_stopped_round_are_picked_up_next_time(self, env):
        env.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(8)}, {"sleep": 30}, {"result": "x"}],
                   [{"result": "沒有再動檔案"}])
        p = await make(env)
        await asyncio.sleep(2.0)
        await env.engine.stop("countdown")
        self.assertEqual(await env.wait_idle("countdown", 20), "stopped")
        self.assertEqual(p.store.versions, [])
        await env.engine.say("countdown", "繼續")
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        self.assertEqual([v["ok"] for v in p.store.versions], [True], "上一輪被停掉時寫的東西，下一輪結束時一起做成版本")


class EngineLimitTests(unittest.TestCase):
    limits = {"timeout_seconds": 3, "max_turns": 3}

    @run
    async def test_timeout_kills_the_agent(self, env):
        env.script([{"write": "app.toml", "content": app_toml("countdown")}, {"sleep": 30}, {"result": "不會到這裡"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown", 30), "failed")
        self.assertIn("超過 3 秒", kinds(p, "result")[-1]["text"])
        self.assertTrue((p.store.app_dir / "app.toml").exists())

    @run
    async def test_too_many_turns_kills_the_agent(self, env):
        env.script([{"write": "main.lua", "content": "-- %d" % i} for i in range(8)] + [{"result": "x"}])
        p = await make(env)
        self.assertEqual(await env.wait_idle("countdown", 30), "failed")
        self.assertIn("超過 3 個回合", kinds(p, "result")[-1]["text"])


class EngineQueueTests(unittest.TestCase):
    limits = {"max_concurrent_rounds": 1}

    @run
    async def test_one_round_at_a_time_per_project_and_a_global_cap_and_stop(self, env):
        env.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(1)}, {"sleep": 1.5}, {"result": "第一輪"}],
                   [{"write": "main.lua", "content": lua_ok(2)}, {"result": "第二輪"}])
        p = await make(env)
        await asyncio.sleep(0.3)
        await env.engine.say("countdown", "再加一句")
        self.assertEqual(len(p.queue), 1, "同一個小專案上一輪還沒結束時，新的話排在後面")
        env.script([{"write": "app.toml", "content": app_toml("other")}, {"sleep": 1}, {"result": "別的專案"}], app="other")
        q = await make(env, "另一個", "other")
        await asyncio.sleep(0.5)
        self.assertEqual(q.status, "queued", "全站同時進行的輪數有上限")
        await env.wait_idle("countdown")
        await env.wait_idle("other")
        users = [e["text"] for e in kinds(p, "user")]
        self.assertEqual(users, ["做一個倒數計時器", "再加一句"])
        self.assertEqual([e["text"] for e in kinds(p, "reply")], ["第一輪", "第二輪"])
        self.assertEqual([e["text"] for e in kinds(q, "reply")], ["別的專案"])

    @run
    async def test_stop_button_stops_the_round(self, env):
        env.script([{"write": "app.toml", "content": app_toml("countdown")}, {"sleep": 30}, {"result": "不會到"}])
        p = await make(env)
        await asyncio.sleep(1.2)
        await env.engine.stop("countdown")
        self.assertEqual(await env.wait_idle("countdown", 15), "stopped")
        self.assertEqual(kinds(p, "result")[-1]["status"], "stopped")


class ExistingAppTests(unittest.TestCase):
    @run
    async def test_existing_app_gets_a_baseline_version_and_can_be_changed_and_restored(self, env):
        """驗收 6 的形狀：既有小專案（已經在 git 裡）打開就能改；改之前先記下原本的版本（第 0 版）。"""
        d = env.root / "old"
        d.mkdir()
        (d / "app.toml").write_text(app_toml("old", "舊的小專案"))
        (d / "main.lua").write_text(lua_ok(5))
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "add old"]):
            subprocess.run(["git", *cmd], cwd=d, check=True, capture_output=True)
        env.script([{"write": "main.lua", "content": lua_ok(77)}, {"weave": ["vibe", "check"]}, {"result": "改成 77"}])
        await env.engine.say("old", "數字改成 77")
        self.assertEqual(await env.wait_idle("old"), "idle")
        p = env.engine.proj("old")
        self.assertEqual([(v["n"], v["ok"], v["sentence"]) for v in p.store.versions], [(0, True, "原本的版本"), (1, True, "數字改成 77")])
        self.assertEqual(len(p.store.versions[0]["thumbs"]), 2)
        self.assertEqual(env.git("log", "-1", "--format=%s", app="old"), "數字改成 77\n")
        await env.engine.revert("old", 0)
        self.assertIn("lua_ok" if False else "5", (d / "main.lua").read_text())
        self.assertEqual(p.store.versions[-1]["reverted_from"], 0)
        a = px(p.store.dir / p.store.versions[0]["thumbs"][0]["file"])
        c = px(p.store.dir / p.store.versions[-1]["thumbs"][0]["file"])
        self.assertEqual(a, c)

    @run
    async def test_an_app_folder_that_is_not_a_repo_gets_one_and_never_touches_an_outer_repo(self, env):
        """A folder put into the workspace by hand is not versioned by whatever repository happens to surround it: vibe makes it its own."""
        subprocess.run(["git", "init", "-q"], cwd=env.root, check=True, capture_output=True)       # the workspace itself sits inside a repository
        d = env.root / "hand"
        d.mkdir()
        (d / "app.toml").write_text(app_toml("hand", "手放進來的"))
        (d / "main.lua").write_text(lua_ok(5))
        env.script([{"write": "main.lua", "content": lua_ok(8)}, {"weave": ["vibe", "check"]}, {"result": "改成 8"}])
        await env.engine.say("hand", "數字改成 8")
        self.assertEqual(await env.wait_idle("hand"), "idle")
        self.assertTrue((d / ".git").is_dir())
        log = env.git("log", "--format=%s", app="hand").split("\n")
        self.assertEqual([x for x in log if x][:1], ["數字改成 8"])
        self.assertEqual(env.git("rev-list", "--all", "--count", app="hand").strip(), "2")             # the import and the round's own
        self.assertEqual(subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=env.root, capture_output=True).returncode, 1)   # the outer repository got no commit

    @run
    async def test_commits_use_the_users_git_identity_not_one_of_the_platform(self, env):
        env.script(good("countdown", 12))
        await make(env)
        self.assertEqual(await env.wait_idle("countdown"), "idle")
        ident = env.git("log", "-1", "--format=%an <%ae>").strip()
        self.assertEqual(ident, "%s <%s>" % (os.environ["GIT_AUTHOR_NAME"], os.environ["GIT_AUTHOR_EMAIL"]))

    @run
    async def test_unknown_project_and_bad_names(self, env):
        for bad in ("nope", "../x", "A b"):
            with self.assertRaises(EngineError):
                await env.engine.say(bad, "x")


class StoreTests(unittest.TestCase):
    def test_vibe_dir_is_never_committed_and_safe_file_is_confined(self):
        root = make_workspace()
        try:
            (root / "a").mkdir()
            (root / "a/app.toml").write_text("id='a'\n")
            asyncio.run(store.ensure_repo(root / "a"))
            st = store.Store(root, "a")
            st.init()
            st.add("user", text="hi")
            st.save_meta(title="x")
            (st.dir / "shots/v1-epaper.png").write_bytes(b"png")
            asyncio.run(store.commit_app(root / "a", "first"))
            files = subprocess.run(["git", "ls-files"], cwd=root / "a", capture_output=True, text=True).stdout.split()
            self.assertEqual(files, [".gitignore", "app.toml"])
            self.assertIsNotNone(st.safe_file("shots/v1-epaper.png"))
            for bad in ("../app.toml", "chat.json", "shots/../chat.json", "/etc/passwd", "shots", "shots/none.png"):
                self.assertIsNone(st.safe_file(bad), bad)
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
