"""螢幕排程（SPEC-SCREEN-SCHEDULE §1）的端到端：真的 Hub、真的 weave-rt（虛擬時鐘）、E1002 的板子描述（假裝置）。

頁面 app 是測試自己寫的小專案（每頁畫自己的名字加一個流水號，並把收到的鍵寫在畫面上）；
Deployer 的牆上時間用假的（FakeWall，UTC 偏移 0，起點 08:00），所以「白天／晚上」由測試決定。
驗：時段蓋不滿／重疊被拒、換頁鍵借走不送給 app、非目前頁的 show 被擋、醒來時選對頁、next_wake 夾在交界、
Hub 重啟後頁碼還在、單頁單時段跟舊行為一樣。
"""
import asyncio
import json
import os
import signal
import unittest
from pathlib import Path

from tests.support import build
from tests.support_deploy import HOST, TOKEN, FakeWall, ProdEnv  # noqa: F401
from tests.paths import TEST_BOARDS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BOARD = "seeed-reterminal-e1002"          # key0＝GREEN、key1＝RIGHT、key2＝LEFT；能力 id 是 screen／sleep
DAY, NIGHT = "07:00-22:00", "22:00-07:00"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 150))


def toml(app):
    return ('id = "%s"\nsummary = "排程測試用的頁面"\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'
            '[needs.b]\nkind = "input.button"\ncount = "all"\noptional = true\n'
            '[needs.z]\nkind = "node.sleep"\ncount = "all"\noptional = true\n' % app)


# 計時器驅動（不會深睡的螢幕）：開機畫一張，每 60 虛擬秒再畫一張；鍵事件寫在畫面上（看得出哪個 app 收到哪顆鍵）
TIMER_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local buttons = weave.need("b") or {}
local n, last, keys = 0, "-", 0
local function draw()
  n = n + 1
  for _, s in ipairs(screens) do
    s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%(word)s #" .. n .. " key=" .. last .. " x" .. keys, tier = "small", color = "black" } } }, %(wake)d)
  end
end
draw()
for _, b in ipairs(buttons) do
  b:on("event", function(ev)
    last = tostring(b.spec.label) .. ":" .. tostring(ev)
    keys = keys + 1
    draw()
  end)
end
weave.every(60, draw)
'''

# 會深睡的螢幕但醒來什麼都不做（當頁 app 有行程、收到 woke 卻不回答：修好之前節點就這樣無聲 missed++）
SILENT_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local sleeps = weave.need("z") or {}
for _, c in ipairs(sleeps) do
  c:on("woke", function() end)
end
weave.every(3600, function() end)
'''

# 會深睡的螢幕但醒來要慢半天才畫（woke 處理裡睡 5.5 秒再 show：正式寬限 4 秒到時它還沒答，正是代答搶先的那種 app）
SLOW_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local sleeps = weave.need("z") or {}
for _, c in ipairs(sleeps) do
  c:on("woke", function()
    weave.sleep(%(delay)s)
    for _, s in ipairs(screens) do
      s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%(word)s", tier = "small", color = "black" } } }, %(wake)d)
    end
  end)
end
'''

# 會深睡的螢幕但醒來忙很久才畫：慢的那段是一條接一條在途的 rpc（模擬實機 home-panel 的照片處理：慢請求在途、答覆到齊才接著畫）
BUSY_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local sleeps = weave.need("z") or {}
for _, c in ipairs(sleeps) do
  c:on("woke", function()
    local t0 = weave.now()
    while weave.now() - t0 < %(busy_for)s do
      for _, h in ipairs(sleeps) do h:hold(30) end
    end
    for _, s in ipairs(screens) do
      s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%(word)s", tier = "small", color = "black" } } }, %(wake)d)
    end
  end)
end
-- 另外兩條獨立的在途迴圈：跟 woke 處理裡那條錯開，讓「手邊有在途 rpc」在任何檢查瞬間都成立
for _ = 1, 2 do
  weave.every(0.01, function()
    for _, h in ipairs(sleeps) do h:hold(30) end
  end)
end
'''

# 會深睡的螢幕：醒了才畫（和 home-panel 一樣）；hint_after_first＝第一次畫過之後，內容沒變只回 hint
WOKE_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local sleeps = weave.need("z") or {}
local drawn = false
for _, c in ipairs(sleeps) do
  c:on("woke", function()
    if %(hint_only)s and drawn then
      c:hint(%(wake)d)
      return
    end
    drawn = true
    for _, s in ipairs(screens) do
      s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%(word)s", tier = "small", color = "black" } } }, %(wake)d)
    end
  end)
end
'''


def shows(env, node="e1"):
    """對節點下過的 show（送到節點的）：[(caller, 畫面文字, next_wake_seconds)]。"""
    out = []
    for e in env.events("rpc_request", method="show", target=node, status="forwarded"):
        els = e["args"]["scene"]["elements"]
        out.append((e["caller"], " ".join(x["text"] for x in els if x.get("kind") == "text"), e["args"].get("next_wake_seconds")))
    return out


def keys_seen(text):
    """頁面畫面上寫的「收到幾個鍵事件」（x 後面的數字；一次按鍵會有好幾個事件：down、up、click）。"""
    return int(text.rsplit(" x", 1)[1])


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    @staticmethod
    def pages(env, wake=1800, **words):
        """寫進暫存 repo：words＝{app: 畫面上的字}。以 'woke:' 開頭的字＝會深睡的版本；'hint:' 開頭＝畫過一次之後只回 hint；'silent:' 開頭＝深睡但醒來不回答；'slow:' 開頭＝深睡但醒來慢 5.5 秒才回答（間隔固定 1800，和別頁的 7200 分得開）。"""
        for app, word in words.items():
            if word.startswith("silent:"):
                lua = SILENT_LUA
            elif word.startswith("slow:"):
                lua = SLOW_LUA % {"word": word[5:], "delay": "5.5", "wake": 1800}
            elif word.startswith("busy:"):
                lua = BUSY_LUA % {"word": word[5:], "busy_for": "9.5", "wake": 1800}
            elif word.startswith(("woke:", "hint:")):
                kind, _, word = word.partition(":")
                lua = WOKE_LUA % {"word": word, "wake": wake, "hint_only": "true" if kind == "hint" else "false"}
            else:
                lua = TIMER_LUA % {"word": word, "wake": wake}
            env.repo.commit(app, "%s 頁面" % app, toml=toml(app), lua=lua)

    @staticmethod
    def slots(day_pages, night_pages=("pn",)):
        return [{"start": "07:00", "end": "22:00", "pages": list(day_pages)}, {"start": "22:00", "end": "07:00", "pages": list(night_pages)}]

    async def set_schedule(self, env, slots, node="e1", **kw):
        r = await env.call("schedule_set", node=node, cap="screen", slots=slots, **kw)
        await env.settle()
        return r


def env_of(**kw):
    return ProdEnv(wall=FakeWall(), tz_offset_minutes=0, schedule_kw={"wake_replay_delay": 0.2}, **kw)


class RejectTests(Base):
    def test_gaps_and_overlaps_are_refused_with_the_minutes_named(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pn="PN")
                await env.add_node("e1", BOARD)
                gap = await self.set_schedule(env, [{"start": "07:00", "end": "21:00", "pages": ["pa"]},
                                                    {"start": "22:00", "end": "07:00", "pages": ["pn"]}])
                self.assertFalse(gap["ok"])
                self.assertEqual(gap["code"], "bad_schedule")
                self.assertIn("21:00-22:00", " ".join(gap["reasons"]))
                over = await self.set_schedule(env, [{"start": "07:00", "end": "23:00", "pages": ["pa"]},
                                                     {"start": "22:00", "end": "07:00", "pages": ["pn"]}])
                self.assertEqual(over["code"], "bad_schedule")
                self.assertIn("22:00-23:00", " ".join(over["reasons"]))
                self.assertEqual(env.deployer.data["schedules"], {})              # 拒絕＝什麼都沒改
                self.assertEqual(env.deployer.data["deployments"], {})            # 頁面也沒被偷偷上線
        run(go())

    def test_unknown_screen_and_missing_keys_are_refused(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pb="PB", pn="PN")
                await env.add_node("e1", BOARD)
                await env.add_node("plain", "sim-mono-128x64")
                bad = await env.call("schedule_set", node="nope", cap="screen", slots=self.slots(["pa"]))
                self.assertEqual(bad["code"], "bad_target")
                # 這塊板子沒有 LEFT／RIGHT 的鍵，又有兩頁的時段：要明說缺什麼，不亂借
                nokeys = await env.call("schedule_set", node="plain", cap="screen", slots=self.slots(["pa", "pb"]))
                self.assertFalse(nokeys["ok"], nokeys)
                self.assertEqual(nokeys["code"], "bad_keys")
                self.assertEqual(env.deployer.data["schedules"], {})
        run(go())

    def test_a_page_that_cannot_go_online_rolls_the_whole_schedule_back(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pn="PN")
                await env.add_node("e1", BOARD)
                r = await self.set_schedule(env, self.slots(["pa", "missing-app"]))
                self.assertFalse(r["ok"])
                self.assertIn("missing-app", r["message"])
                self.assertEqual(env.deployer.data["schedules"], {})
        run(go())


class TwoPagesTests(Base):
    async def day(self, env):
        self.pages(env, pa="PA", pb="PB", pn="PN")
        await env.add_node("e1", BOARD)
        r = await self.set_schedule(env, self.slots(["pa", "pb"]))
        self.assertTrue(r["ok"], r)
        await env.tick(0)
        return r

    def test_only_the_current_page_draws_the_other_is_held_and_not_an_error(self):
        async def go():
            async with env_of() as env:
                r = await self.day(env)
                self.assertEqual(set(r["deployed"]), {"pa", "pb", "pn"})
                await env.tick(60)
                callers = {c for c, _, _ in shows(env)}
                self.assertEqual(callers, {"app:pa"}, shows(env))                  # 送到節點的畫面只有目前這頁畫的
                held = env.events("schedule_held")
                self.assertTrue(any(e["app"] == "pb" for e in held), held)         # 第二頁照常畫，是平台擋下來的
                self.assertFalse(any(e["app"] == "pa" for e in held))
                for app in ("pa", "pb", "pn"):
                    st = await env.status(app)
                    self.assertEqual(st["state"], "running", (app, st["headline"]))
                    self.assertIsNone(st.get("fault"))
                self.assertEqual(env.events("app_error"), [])
        run(go())

    def test_borrowed_keys_turn_the_page_and_are_not_sent_to_the_apps(self):
        async def go():
            async with env_of() as env:
                await self.day(env)
                e1 = env.nodes["e1"]
                await e1.inject("key1", "click")                                   # RIGHT＝下一頁
                await env.settle()
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 1})
                last = shows(env)[-1]
                self.assertEqual(last[0], "hub-deploy")                           # 平台用 pb 記住的最後一張重畫
                self.assertTrue(last[1].startswith("PB #"), last)
                await env.tick(60)                                                # 之後 pb 自己畫的才通過
                self.assertEqual(shows(env)[-1][0], "app:pb")
                await e1.inject("key2", "click")                                   # LEFT＝上一頁
                await env.settle()
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 0})
                self.assertTrue(shows(env)[-1][1].startswith("PA #"))
                await e1.inject("key2", "click")                                   # 頭尾相接：往前一頁回到最後一頁
                await env.settle()
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 1})
                # 兩個 app 都沒有收到被借走的鍵（有收到的話畫面上會寫 key=RIGHT:click／LEFT:click）
                await env.tick(60)
                for _, text, _ in shows(env):
                    self.assertNotIn("RIGHT", text)
                    self.assertNotIn("LEFT", text)
        run(go())

    def test_a_page_change_redraw_asks_for_a_full_refresh_but_the_pages_own_draws_do_not(self):
        async def go():
            async with env_of() as env:
                await self.day(env)
                await env.tick(60)

                def args_of(caller):
                    return [e["args"] for e in env.events("rpc_request", method="show", target="e1", status="forwarded") if e["caller"] == caller]
                self.assertTrue(all("refresh" not in a for a in args_of("app:pa")))       # 頁面自己畫的：照 app 給的（沒給＝節點自己決定）
                await env.nodes["e1"].inject("key1", "click")                              # 換頁：平台重畫新頁最後一張，整頁刷新
                await env.settle()
                self.assertEqual(args_of("hub-deploy")[-1]["refresh"], "full")
                env.wall.advance(14 * 3600)                                                # 換時段也是
                env.deployer.sched.tick()
                await env.settle()
                self.assertEqual(args_of("hub-deploy")[-1]["refresh"], "full")
        run(go())

    def test_other_keys_go_to_the_current_page_only(self):
        async def go():
            async with env_of() as env:
                await self.day(env)
                e1 = env.nodes["e1"]
                await e1.inject("key0", "click")                                   # GREEN：沒被借走，給目前這頁（pa）
                await env.settle()
                self.assertIn("key=GREEN:click", shows(env)[-1][1])
                self.assertTrue(shows(env)[-1][1].startswith("PA"))
                pa_seen = keys_seen(shows(env)[-1][1])
                self.assertGreaterEqual(pa_seen, 1)
                await e1.inject("key1", "click")
                await env.settle()
                await e1.inject("key0", "click")                                   # 換到 pb 之後，綠鍵給 pb
                await env.settle()
                self.assertTrue(shows(env)[-1][1].startswith("PB"), shows(env)[-1])
                self.assertIn("key=GREEN:click", shows(env)[-1][1])               # pb 收到了
                await env.tick(60)
                self.assertEqual(keys_seen([t for c, t, _ in shows(env) if c == "app:pa"][-1]), pa_seen)   # pa 換頁之後沒再收到
        run(go())

    def test_the_test_waits_for_an_app_that_has_not_got_the_processor_yet(self):
        """What ProdEnv.settle promises the tests here: it is over when the apps have done what they were given, not when nothing was seen for a moment. (The app is frozen, as on a computer
        that is too busy to let it run.)"""
        async def go():
            async with env_of() as env:
                await self.day(env)
                pid = env.deployer.runs["pa"].host.proc.pid
                os.kill(pid, signal.SIGSTOP)
                try:
                    await env.nodes["e1"].inject("key0", "click")
                    settling = asyncio.ensure_future(env.settle())
                    await asyncio.wait({settling}, timeout=1.0)
                    self.assertFalse(settling.done())
                finally:
                    os.kill(pid, signal.SIGCONT)
                await settling
                self.assertIn("key=GREEN:click", shows(env)[-1][1])
        run(go())

    def test_a_single_page_slot_borrows_no_keys(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pn="PN")
                await env.add_node("e1", BOARD)
                r = await self.set_schedule(env, self.slots(["pa"]))
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["schedule"]["keys"], {})
                self.assertFalse(r["schedule"]["now"]["keys_lent"])
                await env.nodes["e1"].inject("key1", "click")                      # 一頁：鍵照舊給 app
                await env.settle()
                self.assertIn("key=RIGHT:click", shows(env)[-1][1])
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 0})
        run(go())

    def test_the_default_keys_follow_the_boards_left_and_right_and_can_be_overridden(self):
        async def go():
            async with env_of() as env:
                await self.day(env)
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["keys"], {"prev": "key2", "next": "key1"})
                r = await self.set_schedule(env, self.slots(["pa", "pb"]), prev_key="key0", next_key="key1")
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["schedule"]["keys"], {"prev": "key0", "next": "key1"})
        run(go())

    def test_slot_change_swaps_the_page_and_redraws_from_memory_then_comes_back(self):
        async def go():
            async with env_of() as env:
                await self.day(env)
                await env.tick(60)
                self.assertTrue(shows(env)[-1][1].startswith("PA"))
                env.wall.advance(14 * 3600)                                        # 22:00
                env.deployer.sched.tick()
                await env.settle()
                self.assertEqual(shows(env)[-1][0], "hub-deploy")
                self.assertTrue(shows(env)[-1][1].startswith("PN"), shows(env)[-1])
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 1, "index": 0})
                n = len(shows(env))
                await env.tick(60)                                                 # 晚上：pa、pb 被擋，只有 pn 通過
                self.assertEqual({c for c, _, _ in shows(env)[n:]}, {"app:pn"})
                env.wall.advance(9 * 3600)                                         # 隔天 07:00：回到白天，頁碼回到第一頁
                env.deployer.sched.tick()
                await env.settle()
                self.assertTrue(shows(env)[-1][1].startswith("PA"), shows(env)[-1])
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 0})
        run(go())

    def test_a_stopped_or_faulted_page_is_skipped_instead_of_leaving_the_screen_blank(self):
        async def go():
            async with env_of() as env:
                await self.day(env)
                await env.call("stop", app="pb")
                await env.nodes["e1"].inject("key1", "click")                      # 下一頁：pb 停了，跳過它回到 pa
                await env.settle()
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 0})
        run(go())


class RestartAndOldBehaviourTests(Base):
    def test_the_page_number_survives_a_hub_restart(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pb="PB", pn="PN")
                await env.add_node("e1", BOARD)
                await self.set_schedule(env, self.slots(["pa", "pb"]))
                await env.nodes["e1"].inject("key1", "click")
                await env.settle()
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 1})
                await env.hub.storage.settled()
                saved = json.loads((env.state_path / "state.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 1})     # 寫進狀態檔
                await env.restart()
                await env.add_node("e1", BOARD)
                await env.wait_for(lambda: env.deployer.runs["pb"].host is not None, 10)
                await env.tick(0)
                self.assertEqual(env.deployer.sched.current("e1/screen")[2], "pb")                       # 還停在第二頁
                await env.tick(60)
                self.assertEqual(shows(env)[-1][0], "app:pb")                                            # 重啟後畫的是 pb
        run(go())

    def test_one_slot_one_page_behaves_like_a_plain_deploy(self):
        async def go():
            async with env_of() as env:
                self.pages(env, wake=7200, pa="PA")
                await env.add_node("e1", BOARD)
                r = await self.set_schedule(env, [{"start": "00:00", "end": "24:00", "pages": ["pa"]}])
                self.assertTrue(r["ok"], r)
                self.assertIsNone(r["schedule"]["to_boundary_seconds"])            # 沒有交界
                await env.tick(60)
                sh = shows(env)
                self.assertEqual({c for c, _, _ in sh}, {"app:pa"})
                self.assertEqual({w for _, _, w in sh}, {7200})                     # next_wake 不夾
                self.assertEqual(env.events("schedule_held"), [])
                await env.nodes["e1"].inject("key1", "click")
                await env.settle()
                self.assertIn("key=RIGHT:click", shows(env)[-1][1])                 # 鍵照舊給 app
        run(go())

    def test_a_deploy_without_a_schedule_is_untouched(self):
        async def go():
            async with env_of() as env:
                self.pages(env, wake=7200, pa="PA")
                await env.add_node("e1", BOARD)
                r = await env.deploy("pa", ["e1"])
                self.assertTrue(r["ok"], r)
                await env.tick(60)
                self.assertEqual({w for _, _, w in shows(env)}, {7200})
                self.assertEqual(env.events("schedule_held"), [])
                st = await env.call("schedule_get")
                self.assertEqual(st["schedules"], [])
        run(go())


class StateAndContractTests(unittest.TestCase):
    def test_an_old_state_file_without_schedules_loads_with_none(self):
        import tempfile
        from pathlib import Path
        from hub.deploystate import SCHEMA, StateDir
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="edgeweave-old-state-") as d:
            (Path(d) / "state.json").write_text(json.dumps({"schema": SCHEMA, "deployments": {}, "nodes": {}, "seq": 3}), encoding="utf-8")
            data = StateDir(d).load()
            self.assertEqual(data["schedules"], {})
            self.assertEqual(data["seq"], 3)

    def test_page_change_redraws_ask_for_a_full_refresh_only_if_the_contract_has_one(self):
        from types import SimpleNamespace
        from hub.deployschedule import Scheduler

        def stub(extra):
            show = {"scene": "Scene", "next_wake_seconds": "int?", **extra}
            return SimpleNamespace(hub=None, c={"capabilities": {"display.scene": {"methods": {"show": {"args": show}}}}})
        self.assertEqual(Scheduler(stub({})).page_change_args, {})
        self.assertEqual(Scheduler(stub({"refresh": "RefreshMode?"})).page_change_args, {"refresh": "full"})


class ClaimTests(Base):
    def test_another_app_cannot_take_a_scheduled_screen_without_replace(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pb="PB", pn="PN", intruder="XX")
                await env.add_node("e1", BOARD)
                await self.set_schedule(env, self.slots(["pa", "pb"]))
                r = await env.deploy("intruder", ["e1"])
                self.assertFalse(r["ok"])
                self.assertEqual(r["code"], "conflict")
                self.assertIn("schedule e1/screen", r["conflicts"][0]["used_by"])
                r = await env.deploy("intruder", ["e1"], replace=True)             # 取代＝整個排程拆掉
                self.assertTrue(r["ok"], r)
                self.assertEqual(env.deployer.data["schedules"], {})
                self.assertEqual(env.deployer.data["deployments"]["pa"]["state"], "stopped")
        run(go())

    def test_replace_the_schedule_and_clear_back_to_one_app(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pb="PB", pn="PN", pz="PZ")
                await env.add_node("e1", BOARD)
                await self.set_schedule(env, self.slots(["pa", "pb"]))
                r = await self.set_schedule(env, self.slots(["pa", "pz"]))          # 改排程：pb 不用了
                self.assertTrue(r["ok"], r)
                self.assertEqual(env.deployer.data["deployments"]["pb"]["state"], "stopped")
                got = await env.call("schedule_get", node="e1")
                self.assertEqual([p["app"] for p in got["schedules"][0]["pages"]], ["pa", "pz", "pn"])
                r = await env.call("schedule_clear", node="e1", cap="screen", keep="pa")
                self.assertTrue(r["ok"], r)
                self.assertEqual(env.deployer.data["schedules"], {})
                self.assertEqual(env.deployer.data["deployments"]["pa"]["state"], "active")
                self.assertEqual(env.deployer.data["deployments"]["pz"]["state"], "stopped")
                self.assertFalse((await env.call("schedule_clear", node="e1", cap="screen"))["ok"])    # 已經沒有了
        run(go())


class SleepyScreenTests(Base):
    """E1002 是會深睡的螢幕：醒了才換頁、next_wake_seconds 夾在時段交界。"""

    async def sleepy(self, env, day=("pa",), wake=7200, **words):
        self.pages(env, wake=wake, pn="woke:PN", **words)
        await env.add_node("e1", BOARD, deep=True)
        await env.cycle("e1", "first_boot", wait=0.3)                              # 先醒來一次、沒人理：正式場記住它的能力
        r = await self.set_schedule(env, self.slots(day))
        self.assertTrue(r["ok"], r)

    def test_wake_picks_the_page_of_the_time_slot_and_clamps_next_wake_to_the_boundary(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env, pa="woke:PA")
                w = await env.cycle("e1", "timer", wait=6.0)                       # 08:00，白天，離交界 14 小時 > 7200
                self.assertTrue(w["answered"], w)
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))
                self.assertEqual(shows(env)[-1][2], 7200)
                self.assertEqual(w["sleep_seconds"], 7200)
                env.wall.advance(13 * 3600 + 30 * 60)                              # 21:30：離 22:00 只剩 1800 秒
                w = await env.cycle("e1", "timer", wait=6.0)
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))
                self.assertEqual(shows(env)[-1][2], 1800)                          # 7200 被夾到交界
                self.assertEqual(w["sleep_seconds"], 1800)
                env.wall.advance(1800 + 3600)                                      # 22:30：晚上
                n = len(shows(env))
                w = await env.cycle("e1", "timer", wait=6.0)
                self.assertEqual(shows(env)[-1][:2], ("app:pn", "PN"))              # 醒來時選對頁：這時候 pa 也會醒來、但被擋
                self.assertEqual(shows(env)[-1][2], 7200)                          # 離 07:00 還有 8.5 小時：不夾
                self.assertEqual({c for c, _, _ in shows(env)[n:]}, {"app:pn"})
        run(go())

    def test_a_hint_is_clamped_too(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env, pa="hint:PA")
                await env.cycle("e1", "timer", wait=6.0)                           # 08:00 第一次：畫
                env.wall.advance(13 * 3600 + 45 * 60)                              # 21:45：只剩 900 秒
                w = await env.cycle("e1", "timer", wait=6.0)                       # pa 內容沒變，只回 hint
                self.assertEqual(w["sleep_seconds"], 900)
        run(go())

    def test_a_page_that_only_hints_gets_its_last_picture_back_after_another_page_drew(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env, pa="hint:PA")
                await env.cycle("e1", "timer", wait=6.0)                           # 白天：pa 畫
                env.wall.advance(14 * 3600 + 1800)                                 # 22:30
                await env.cycle("e1", "timer", wait=6.0)                           # 晚上：pn 畫（pa 只回 hint，被擋）
                self.assertEqual(shows(env)[-1][0], "app:pn")
                env.wall.advance(9 * 3600)                                         # 07:30 隔天：pa 內容沒變，只回 hint
                before = len(shows(env))
                w = await env.cycle("e1", "timer", wait=6.0)
                self.assertTrue(w["answered"], w)
                new = shows(env)[before:]
                self.assertEqual([(c, t) for c, t, _ in new], [("app:pa", "PA")])  # 平台把 hint 換成 pa 最後一張畫面
                self.assertEqual(new[0][2], 7200)
        run(go())

    def test_early_wake_just_before_the_boundary_counts_as_the_new_slot(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env, pa="woke:PA")
                env.wall.advance(14 * 3600 - 10)                                   # 21:59:50，節點計時器早了 10 秒醒來
                await env.cycle("e1", "timer", wait=6.0)
                self.assertEqual(shows(env)[-1][:2], ("app:pn", "PN"))
        run(go())


class FreezeSlotTests(Base):
    """凍結時段（--slot 01:00-07:00=freeze）：沒有任何 app 能 show；會睡的節點直接睡到時段結束。"""

    FREEZE = [{"start": "07:00", "end": "22:00", "pages": ["pa"]}, {"start": "22:00", "end": "01:00", "pages": ["pn"]},
              {"start": "01:00", "end": "07:00", "pages": [], "freeze": True}]

    async def sleepy(self, env, wake=1800):
        self.pages(env, wake=wake, pa="woke:PA", pn="woke:PN")
        await env.add_node("e1", BOARD, deep=True)
        await env.cycle("e1", "first_boot", wait=0.3)
        r = await self.set_schedule(env, self.FREEZE)
        self.assertTrue(r["ok"], r)
        return r

    def test_nobody_can_show_and_the_sleepy_node_sleeps_until_the_slot_ends(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env)                                             # 兩頁都想 30 分鐘後再來
                env.wall.advance(18 * 3600)                                        # 02:00：凍結中
                n = len(shows(env))
                w = await env.cycle("e1", "timer", wait=6.0)
                self.assertTrue(w["answered"], w)
                self.assertEqual(len(shows(env)), n, shows(env)[n:])               # 沒有任何畫面送到節點
                self.assertEqual(w["sleep_seconds"], 5 * 3600)                     # 睡到 07:00，不是 app 想要的 1800
                self.assertTrue(env.events("schedule_held"))
                self.assertEqual(env.events("app_error"), [])
                # 被擋下不算故障，算「畫過了」。The first app that speaks sends the device to sleep (that is the point of the slot), so whether the other one still gets a word in
                # during this wake is up to the two processes: one that did not is waiting for the next wake.
                held = {e["app"] for e in env.events("schedule_held")}
                for app in ("pa", "pn"):
                    st = await env.status(app)
                    self.assertEqual(st["state"], "running" if app in held else "waiting_wake", (app, st["headline"]))
        run(go())

    def test_the_wake_before_the_freeze_starts_is_clamped_to_it_and_one_just_before_it_counts_as_frozen(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env, wake=7200)
                env.wall.advance(16 * 3600 + 30 * 60)                              # 08:00 → 00:30：離凍結還有 30 分鐘
                w = await env.cycle("e1", "timer", wait=6.0)                       # 還在 22:00-01:00 的 pn 時段
                self.assertEqual(shows(env)[-1][:2], ("app:pn", "PN"))
                self.assertEqual(w["sleep_seconds"], 1800)                         # 7200 被夾在凍結開始
                env.wall.advance(30 * 60 - 10)                                     # 00:59:50：節點計時器早了 10 秒
                n = len(shows(env))
                w = await env.cycle("e1", "timer", wait=6.0)
                self.assertEqual(len(shows(env)), n)                               # 算進凍結時段：不畫
                self.assertEqual(w["sleep_seconds"], 6 * 3600 + 10)                # 到 07:00 真正的剩餘時間
        run(go())

    def test_waking_at_seven_draws_again_and_an_early_wake_counts_as_the_new_slot(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env)
                env.wall.advance(23 * 3600 - 10)                                   # 08:00 → 06:59:50（07:00 前 10 秒）
                w = await env.cycle("e1", "timer", wait=6.0)
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))             # 早醒的算新時段
                env.wall.advance(1800)
                await env.cycle("e1", "timer", wait=6.0)
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))
        run(go())

    def test_a_screen_without_sleep_is_frozen_too_but_gets_no_sleep_hint(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pn="PN")
                await env.add_node("p1", "sim-mono-128x64")                        # 沒有 node.sleep 的螢幕
                r = await self.set_schedule(env, self.FREEZE, node="p1")
                self.assertTrue(r["ok"], r)
                env.wall.advance(18 * 3600)                                        # 02:00
                await env.tick(0)
                n, mark = len(shows(env, "p1")), env.hub.trace.events[-1]["n"] + 1
                await env.tick(120)                                                # 兩頁的計時器各畫了好幾次
                self.assertEqual(len(shows(env, "p1")), n, shows(env, "p1")[n:])
                self.assertTrue([e for e in env.events("schedule_held") if e["n"] >= mark])
                hints = [e for e in env.events("rpc_request", method="hint", target="p1", status="forwarded") if e["n"] >= mark]
                self.assertEqual(hints, [])                                        # 不會睡的節點：不替它設睡眠
        run(go())

    def test_the_schedule_view_says_which_slot_is_frozen_and_all_frozen_is_refused(self):
        async def go():
            async with env_of() as env:
                r = await self.sleepy(env)
                self.assertEqual([x["freeze"] for x in r["schedule"]["slots"]], [True, False, False])
                again = await env.call("schedule_get", node="e1", cap="screen")
                self.assertEqual(again["schedules"][0]["slots"][0]["pages"], [])
                bad = await env.call("schedule_set", node="e1", cap="screen",
                                     slots=[{"start": "00:00", "end": "24:00", "pages": [], "freeze": True}])
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["code"], "bad_schedule")
        run(go())

    def test_the_hub_restart_keeps_the_frozen_slot(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env)
                await env.restart()
                again = await env.call("schedule_get", node="e1", cap="screen")
                self.assertEqual([x["freeze"] for x in again["schedules"][0]["slots"]], [True, False, False])
        run(go())


class PageSoundTests(Base):
    """換頁提示音：按鍵換頁時先對同一個節點的 audio.tone（E1002 是 buzzer）響一聲，再送新頁的 show。"""

    @staticmethod
    def tones(env, node="e1"):
        return [e for e in env.events("rpc_request", method="play", target=node, status="forwarded")]

    @staticmethod
    def redraws(env, node="e1"):
        return [e for e in env.events("rpc_request", method="show", target=node, status="forwarded") if e["caller"] == "hub-deploy"]

    async def day(self, env, **kw):
        self.pages(env, pa="PA", pb="PB", pn="PN")
        await env.add_node("e1", BOARD)
        r = await self.set_schedule(env, self.slots(["pa", "pb"]), **kw)
        self.assertTrue(r["ok"], r)
        await env.tick(0)
        return r

    def test_a_page_turn_beeps_first_then_redraws_low_for_previous_high_for_next(self):
        async def go():
            async with env_of() as env:
                await self.day(env)                                                # 沒設定＝節點有 audio.tone 就響
                e1 = env.nodes["e1"]
                await e1.inject("key1", "click")                                   # RIGHT＝下一頁
                await env.settle()
                t1, r1 = self.tones(env), self.redraws(env)
                self.assertEqual([e["args"] for e in t1], [{"hz": 1800, "ms": 70}])
                self.assertEqual(t1[0]["caller"], "hub-deploy")
                self.assertLess(t1[0]["n"], r1[-1]["n"])                           # 先響，再送新頁的 show
                await e1.inject("key2", "click")                                   # LEFT＝上一頁：音比較低
                await env.settle()
                t2, r2 = self.tones(env), self.redraws(env)
                self.assertEqual([e["args"]["hz"] for e in t2], [1800, 1000])
                self.assertLess(t2[1]["n"], r2[-1]["n"])
                self.assertTrue(all(30 <= e["args"]["ms"] <= 100 for e in t2))
                self.assertEqual(len(t2), 2)                                       # 一次按鍵只響一聲（down／up／click 事件只有 click 算）
        run(go())

    def test_off_means_silent_and_the_setting_shows_in_the_view(self):
        async def go():
            async with env_of() as env:
                r = await self.day(env, page_sound=False)
                self.assertEqual(r["schedule"]["page_sound"], {"setting": "off", "active": False})
                await env.nodes["e1"].inject("key1", "click")
                await env.settle()
                self.assertEqual(self.tones(env), [])
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 1})   # 換頁照常
                self.assertTrue(self.redraws(env))
        run(go())

    def test_on_is_the_default_when_the_node_has_a_buzzer(self):
        async def go():
            async with env_of() as env:
                r = await self.day(env)
                self.assertEqual(r["schedule"]["page_sound"], {"setting": "auto", "active": True})
                r = await self.set_schedule(env, self.slots(["pa", "pb"]), page_sound=True)
                self.assertEqual(r["schedule"]["page_sound"], {"setting": "on", "active": True})
        run(go())

    def test_a_node_without_audio_tone_just_skips_the_sound(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pb="PB", pn="PN")
                text = (TEST_BOARDS / ("%s.toml" % BOARD)).read_text(encoding="utf-8")
                self.assertIn('[[capability]]\nid   = "buzzer"\nkind = "audio.tone"\n\n', text)
                quiet = Path(env.tmp) / "e1002-quiet.toml"                         # 同一塊板子，拿掉蜂鳴器
                quiet.write_text(text.replace('[[capability]]\nid   = "buzzer"\nkind = "audio.tone"\n\n', ""), encoding="utf-8")
                await env.add_node("e1", str(quiet))
                r = await self.set_schedule(env, self.slots(["pa", "pb"]), page_sound=True)   # 明明設了 on，節點沒有就略過
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["schedule"]["page_sound"], {"setting": "on", "active": True})
                await env.tick(0)
                await env.nodes["e1"].inject("key1", "click")
                await env.settle()
                self.assertEqual(self.tones(env), [])
                self.assertEqual(env.deployer.data["schedules"]["e1/screen"]["page"], {"slot": 0, "index": 1})   # 換頁照常、沒有任何錯誤
                self.assertTrue(self.redraws(env))
                self.assertEqual(env.events("schedule_error"), [])
                self.assertEqual(env.events("app_error"), [])
        run(go())

    def test_a_single_page_press_beeps_once_but_a_frozen_slot_never_does(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pb="PB", pn="PN")
                await env.add_node("e1", BOARD)
                slots = [{"start": "07:00", "end": "22:00", "pages": ["pa"]}, {"start": "22:00", "end": "07:00", "pages": [], "freeze": True}]
                r = await self.set_schedule(env, slots)
                self.assertTrue(r["ok"], r)
                await env.tick(0)
                await env.nodes["e1"].inject("key1", "click")                      # 只有一頁：不換頁，但按一次響一聲（下一頁的高音）
                await env.settle()
                self.assertEqual([e["args"] for e in self.tones(env)], [{"hz": 1800, "ms": 70}])
                await env.nodes["e1"].inject("key2", "click")                      # 同一 boot 再按：只響第一次（down／up／click 與連續按鍵不重複觸發）
                await env.settle()
                self.assertEqual(len(self.tones(env)), 1)
                env.wall.advance(16 * 3600)                                        # 00:00：凍結時段
                env.deployer.sched.tick()
                await env.settle()
                await env.nodes["e1"].inject("key1", "click")
                await env.nodes["e1"].inject("key2", "click")
                await env.settle()
                self.assertEqual(len(self.tones(env)), 1, "凍結時段不響（也不會因為先前響過而誤判）")
        run(go())

    def test_a_single_page_press_respects_the_off_setting(self):
        async def go():
            async with env_of() as env:
                self.pages(env, pa="PA", pb="PB", pn="PN")
                await env.add_node("e1", BOARD)
                slots = [{"start": "07:00", "end": "22:00", "pages": ["pa"]}, {"start": "22:00", "end": "07:00", "pages": ["pn"]}]
                r = await self.set_schedule(env, slots, page_sound=False)
                self.assertTrue(r["ok"], r)
                await env.tick(0)
                await env.nodes["e1"].inject("key1", "click")
                await env.settle()
                self.assertEqual(self.tones(env), [], "page_sound=off 時單頁按壓也不響（靜音設定管全部的平台提示音）")
        run(go())


class SinglePageButtonWakeTests(Base):
    """單頁時段按鍵喚醒（E1002 2026-12-20：三次按鍵喚醒只收到 hint、無聲無畫面）：hint 換成當頁最後一張全刷、每 boot 一次；
    定時喚醒的 hint 照常放行（不重刷）；模擬器按鍵喚醒是 GREEN（key0），Hub 不出聲——那顆鍵的短音由裝置端連線前響。"""

    FREEZE = [{"start": "07:00", "end": "22:00", "pages": ["pa"]}, {"start": "22:00", "end": "01:00", "pages": ["pn"]},
              {"start": "01:00", "end": "07:00", "pages": [], "freeze": True}]

    @staticmethod
    def tones(env, node="e1"):
        return [e for e in env.events("rpc_request", method="play", target=node, status="forwarded")]

    async def sleepy(self, env, slots=None, **words):
        self.pages(env, wake=7200, pn="woke:PN", **words)
        await env.add_node("e1", BOARD, deep=True)
        await env.cycle("e1", "first_boot", wait=0.3)
        r = await self.set_schedule(env, slots or self.slots(("pa",)))
        self.assertTrue(r["ok"], r)
        return r

    def test_button_wake_redraws_the_page_in_full_once_a_timer_wake_does_not(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env, pa="hint:PA")
                await env.cycle("e1", "timer", wait=6.0)                           # 第一次：pa 畫（owner＝pa、留底）
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))
                n = len(shows(env))
                await env.cycle("e1", "button", wait=6.0)                          # 按鍵喚醒：pa 只回 hint → 平台換成最後一張
                new = shows(env)[n:]
                self.assertEqual([(c, t) for c, t, _ in new], [("app:pa", "PA")], "hint 被換成當頁畫面送出恰一次")
                if env.deployer.sched.page_change_args:                            # 板子有宣告 refresh 模式時是整頁刷
                    last = [e for e in env.events("rpc_request", method="show", target="e1", status="forwarded")][-1]
                    self.assertEqual(last["args"].get("refresh"), "full")
                self.assertEqual(self.tones(env), [], "GREEN 喚醒由裝置端短音回應，Hub 不出聲（不會同一次按壓兩聲）")
                n = len(shows(env))
                await env.cycle("e1", "timer", wait=6.0)                           # 定時喚醒：hint 照常放行，不重刷、不響
                self.assertEqual(len(shows(env)), n)
                self.assertEqual(self.tones(env), [])
        run(go())

    def test_a_frozen_slot_button_wake_neither_tones_nor_redraws(self):
        async def go():
            async with env_of() as env:
                await self.sleepy(env, slots=self.FREEZE, pa="woke:PA")
                env.wall.advance(18 * 3600)                                        # 02:00：凍結中
                n = len(shows(env))
                await env.cycle("e1", "button", wait=6.0)
                self.assertEqual(len(shows(env)), n, "凍結時段按鍵喚醒不重畫")
                self.assertEqual(self.tones(env), [])
        run(go())


class UnansweredWakeTests(Base):
    """當頁 app 醒來不回答（E1002 卡在測試卡的根因）：被擋的回答要留下 held_reason，平台要在寬限後代送 sleep.hint，
    連續 missed 達門檻要在排程 view／trace 警示並點名當頁 app，而不是讓節點無聲 missed++。"""

    def env1(self):
        return ProdEnv(wall=FakeWall(), tz_offset_minutes=0, schedule_kw={"wake_replay_delay": 1.0})

    async def sleepy(self, env, wake=7200, **words):
        self.pages(env, wake=wake, pn="woke:PN", **words)
        await env.add_node("e1", BOARD, deep=True)
        await env.cycle("e1", "first_boot", wait=0.3)
        r = await self.set_schedule(env, self.slots(["pa"]))
        self.assertTrue(r["ok"], r)

    async def silent_sleepy(self, env):
        self.pages(env, wake=7200, pa="silent:PA", pn="woke:PN")
        await env.add_node("e1", BOARD, deep=True)
        await env.cycle("e1", "first_boot", wait=0.3)                          # 先醒一次記住能力
        r = await self.set_schedule(env, self.slots(["pa"]))
        self.assertTrue(r["ok"], r)
        await env.cycle("e1", "timer", wait=6.0)                               # 熱身：行程在這次醒來才啟動、之後常駐
        await env.settle()
        from hub.deployschedule import fresh_health
        env.deployer.data["schedules"]["e1/screen"]["health"] = fresh_health()  # 熱身那次的計數不算進下面的序列
        env.deployer.save()
        return env.deployer.sched.view("e1/screen")["wake_health"]

    def test_a_silent_current_page_gets_a_platform_sleep_hint_and_warns_at_three_in_a_row(self):
        async def go():
            async with self.env1() as env:
                base = await self.silent_sleepy(env)
                for i in (1, 2, 3):
                    w = await env.cycle("e1", "timer", wait=6.0)
                    self.assertTrue(w["answered"], w)                          # 平台代答了，不是等滿逾時
                    self.assertEqual(w["missed"], 0, w)                        # 節點端 missed 不再無聲累積
                    self.assertEqual(w["sleep_seconds"], 7200, w)              # 用被擋下那次回答的間隔
                    v = env.deployer.sched.view("e1/screen")
                    h = v["wake_health"]
                    self.assertEqual(h["missed"], base["missed"] + i)
                    self.assertEqual(h["consecutive_missed"], base["consecutive_missed"] + i)
                    self.assertEqual(h["answered"], base["answered"])
                    self.assertIsNone(h["last_show_at"])
                    if i < 3:
                        self.assertIsNone(v["wake_warning"], v)
                v = env.deployer.sched.view("e1/screen")
                self.assertEqual(v["wake_warning"]["app"], "pa")               # 警示點名當頁 app
                self.assertEqual(v["wake_warning"]["consecutive_missed"], 3)
                held = [e for e in env.events("schedule_held") if e.get("held_reason") == "current_unanswered_no_replay"]
                self.assertTrue(held, env.events("schedule_held"))
                self.assertTrue(all(e.get("current_app") == "pa" for e in held))
                subs = env.events("schedule_sleep_hint", app="pa")
                self.assertGreaterEqual(len(subs), 3)
                self.assertTrue(all(e["ok"] and e["held_reason"] == "sleep_hint_substituted" for e in subs))
                warns = env.events("schedule_wake_warning", app="pa")
                self.assertEqual(len(warns), 1, warns)
                self.assertEqual(warns[0]["consecutive_missed"], 3)
                await env.hub.storage.settled()
                saved = json.loads((env.state_path / "state.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["schedules"]["e1/screen"]["health"]["missed"], v["wake_health"]["missed"])
                self.assertEqual(saved["schedules"]["e1/screen"]["health"]["last_held_reason"]["reason"],
                                 "sleep_hint_substituted")
                self.assertEqual(env.events("app_error"), [])
        run(go())

    def test_a_current_page_that_answers_counts_answered_and_is_never_substituted(self):
        async def go():
            async with self.env1() as env:
                await self.sleepy(env, pa="woke:PA")
                self.assertEqual(env.events("schedule_sleep_hint"), [])
                w = await env.cycle("e1", "timer", wait=6.0)
                self.assertTrue(w["answered"], w)
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))
                v = env.deployer.sched.view("e1/screen")
                h = v["wake_health"]
                self.assertGreaterEqual(h["answered"], 1)
                self.assertEqual(h["missed"], 0)
                self.assertEqual(h["consecutive_missed"], 0)
                self.assertIsNotNone(h["last_show_at"])
                self.assertEqual((h["last_show_app"], h["last_show_text"]), ("pa", "PA"))   # 面板凍在哪一張要指得出來
                self.assertIsNone(v["wake_warning"])
                self.assertEqual(env.events("schedule_sleep_hint"), [])
        run(go())

    def test_a_slow_current_page_answer_at_five_and_a_half_seconds_is_not_preempted(self):
        """當頁 app 活著但回答慢（5.5 秒，正式寬限 4 秒、節點回答窗 20 秒）：別頁 pn 先醒先被 held（待答間隔 7200），
        寬限到時不能由平台先代送 sleep.hint 把節點睡死一整段——要先請節點 hold 多留一次、等真的回答；app 真的送到了才算 answered。"""
        async def go():
            # 不縮寬限：用正式的 4 秒；app 時鐘用真的（virtual_clock 關掉，weave.sleep(5.5) 就是真實的 5.5 秒，和實機一樣）
            env = ProdEnv(wall=FakeWall(), tz_offset_minutes=0)
            env.kw["virtual_clock"] = False
            async with env:
                self.pages(env, wake=7200, pa="slow:PA", pn="woke:PN")
                await env.add_node("e1", BOARD, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)
                r = await self.set_schedule(env, self.slots(["pa", "pn"]))
                self.assertTrue(r["ok"], r)
                w = await env.cycle("e1", "timer", wait=12.0)                  # 熱身：行程起來、慢回一次（機制先跑通）
                self.assertTrue(w["answered"], w)
                from hub.deployschedule import fresh_health
                env.deployer.data["schedules"]["e1/screen"]["health"] = fresh_health()   # 熱身的計數不算進量測那次
                env.deployer.save()
                h0 = env.deployer.sched.view("e1/screen")["wake_health"]
                hints0 = len(env.events("schedule_sleep_hint"))
                redraws0 = len(env.events("schedule_redraw", app="pa"))
                w = await env.cycle("e1", "timer", wait=12.0)
                self.assertTrue(w["answered"], w)
                self.assertEqual(w["sleep_seconds"], 1800, w)                  # pa 自己的間隔，不是代答用的 7200
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))        # 最新一張是 pa 這次醒來真的送到的
                v = env.deployer.sched.view("e1/screen")
                h = v["wake_health"]
                self.assertEqual(h["missed"], h0["missed"])
                self.assertEqual(h["consecutive_missed"], 0)
                self.assertGreaterEqual(h["answered"], h0["answered"] + 1)
                self.assertEqual(len(env.events("schedule_sleep_hint")), hints0)          # 平台沒有搶先代答
                self.assertEqual(len(env.events("schedule_redraw", app="pa")), redraws0)  # 也不是重畫舊圖冒充新圖
                self.assertTrue(env.events("schedule_wake_extended", app="pa"))           # 寬限到時 app 還活著：先 hold 延一次
                self.assertEqual(env.events("app_error"), [])
        run(go())

    def test_a_busy_slow_page_still_answering_at_the_second_grace_is_not_preempted(self):
        """當頁 app 慢超過兩次寬限（實機 home-panel 21:00 的形態：醒來 8 秒還沒答、慢的是在途的照片 rpc）：
        平台在第二次寬限到時不能代送 sleep.hint 把節點睡死——app 手邊還有在途工作就要再 hold 續延，
        直到它真的送到；代答只留給行程不在或已閒下來的 app。"""
        async def go():
            env = ProdEnv(wall=FakeWall(), tz_offset_minutes=0)
            env.kw["virtual_clock"] = False
            async with env:
                self.pages(env, wake=7200, pa="busy:PA", pn="woke:PN")
                await env.add_node("e1", BOARD, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)
                r = await self.set_schedule(env, self.slots(["pa", "pn"]))
                self.assertTrue(r["ok"], r)
                w = await env.cycle("e1", "timer", wait=16.0)                   # 熱身
                self.assertTrue(w["answered"], w)
                from hub.deployschedule import fresh_health
                env.deployer.data["schedules"]["e1/screen"]["health"] = fresh_health()
                env.deployer.save()
                h0 = env.deployer.sched.view("e1/screen")["wake_health"]
                hints0 = len(env.events("schedule_sleep_hint"))
                ext0 = len(env.events("schedule_wake_extended", app="pa"))
                w = await env.cycle("e1", "timer", wait=16.0)
                self.assertTrue(w["answered"], w)
                self.assertEqual(w["sleep_seconds"], 1800, w)                   # pa 自己的間隔，不是代答的 7200
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))         # 最新一張是 pa 這次醒來真的送到的
                v = env.deployer.sched.view("e1/screen")
                self.assertEqual(v["wake_health"]["missed"], h0["missed"])
                self.assertEqual(len(env.events("schedule_sleep_hint")), hints0)      # 平台沒有搶先代答
                self.assertGreaterEqual(len(env.events("schedule_wake_extended", app="pa")) - ext0, 2)  # 續延不只一次
                self.assertEqual(env.events("app_error"), [])
        run(go())

    def test_extend_wake_bounds(self):
        """續延的邊界（單元層）：行程在＋在途 rpc 在 → 續延到回答窗封頂；行程在但閒下 → 只延第一次；
        行程不在 → 不延；已回答 → 不延。"""
        import asyncio as _asyncio
        from types import SimpleNamespace
        from hub.deployschedule import Scheduler

        def make(pending, host=True, answered=False, delay=1.0, window=3.0, done=None):
            holds, emitted = [], []
            async def call(nid, cap, method, args):
                holds.append(args)
            hub = SimpleNamespace(
                directory=SimpleNamespace(nodes={"nid1": {"name": "e1", "boot_id": "b1"}}),
                pending=pending, clock=lambda: 100.0, rpc_done={} if done is None else {"app-pa": done},
                trace=SimpleNamespace(emit=lambda ev, **kw: emitted.append((ev, kw))))
            run = SimpleNamespace(host=SimpleNamespace(ep=SimpleNamespace(node_id="app-pa")) if host else None,
                                  stopping=False)
            deployer = SimpleNamespace(
                hub=hub, runs={"pa": run}, clock=lambda: 0.0,
                c={"capabilities": {"display.scene": {"methods": {"show": {"args": {"scene": "Scene"}}}}}},
                data={"schedules": {"e1/screen": {"health": {}}}},
                _cap_id=lambda node, kind: "sleepcap",
                caller=SimpleNamespace(call=call))
            sched = Scheduler(deployer, wake_replay_delay=delay, wake_answer_window=window)
            if answered:
                sched._wake_of("e1/screen", "b1")["answered"].add("pa")
            return sched, holds, emitted

        busy = {1: SimpleNamespace(caller=SimpleNamespace(node_id="app-pa"))}
        # 一直忙：延到回答窗封頂（delay 1 秒、窗 3 秒 → 3 次），第四次不再延
        sched, holds, emitted = make(busy)
        got = [_asyncio.run(sched._extend_wake("e1/screen", "e1", "nid1", "pa")) for _ in range(4)]
        self.assertEqual(got, [True, True, True, False], got)
        self.assertEqual(len(holds), 3)
        self.assertEqual([e[1].get("extensions") for e in emitted], [1, 2, 3])
        # 行程活著但手邊沒在途工作：只延第一次，第二次照舊代答路徑
        sched, holds, _ = make({})
        self.assertTrue(_asyncio.run(sched._extend_wake("e1/screen", "e1", "nid1", "pa")))
        self.assertFalse(_asyncio.run(sched._extend_wake("e1/screen", "e1", "nid1", "pa")))
        self.assertEqual(len(holds), 1)
        # Between two calls: nothing in flight at this very moment, the last answer 0.3 s old. The app works on; it is not silent
        sched, holds, _ = make({}, done=99.7)
        got = [_asyncio.run(sched._extend_wake("e1/screen", "e1", "nid1", "pa")) for _ in range(4)]
        self.assertEqual(got, [True, True, True, False], got)                    # the same upper bound
        # The last answer is long ago: it is silent
        sched, holds, _ = make({}, done=95.0)
        self.assertEqual([_asyncio.run(sched._extend_wake("e1/screen", "e1", "nid1", "pa")) for _ in range(2)], [True, False])
        # 行程不在：一次都不延
        sched, holds, _ = make(busy, host=False)
        self.assertFalse(_asyncio.run(sched._extend_wake("e1/screen", "e1", "nid1", "pa")))
        self.assertEqual(holds, [])
        # 已回答：不延
        sched, holds, _ = make(busy, answered=True)
        self.assertFalse(_asyncio.run(sched._extend_wake("e1/screen", "e1", "nid1", "pa")))
        self.assertEqual(holds, [])

    def test_replaying_the_last_picture_does_not_reset_the_unanswered_streak(self):
        """當頁 app 行程還在但邏輯靜默、螢幕停在別頁時，平台把當頁最後一張重畫到屏上是「平台代答」不是 app 回答：
        連續未答不能被重播歸零（否則陳舊畫面永遠不警示），重播交付要另外記 last_replay_at，不冒充 app 的成功 show。"""
        async def go():
            async with self.env1() as env:
                self.pages(env, wake=7200, pa="woke:PA", pn="woke:PN")
                await env.add_node("e1", BOARD, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)
                r = await self.set_schedule(env, self.slots(["pa", "pn"]))
                self.assertTrue(r["ok"], r)
                w = await env.cycle("e1", "timer", wait=6.0)                   # pa 先畫一張（last 圖存在）
                self.assertTrue(w["answered"], w)
                self.assertEqual(shows(env)[-1][:2], ("app:pa", "PA"))
                env.repo.commit("pa", "v2 靜默", toml=toml("pa"), lua=SILENT_LUA)   # pa 更新成醒來不回答（行程還在）
                self.assertTrue((await env.deploy("pa", ["e1"]))["ok"])
                await env.settle()
                from hub.deployschedule import fresh_health
                env.deployer.data["schedules"]["e1/screen"]["health"] = fresh_health()
                env.deployer.save()
                env.deployer.sched.owner["e1/screen"] = "pn"                   # 螢幕停在別頁 pn，現在輪到 pa
                for i in (1, 2, 3):
                    w = await env.cycle("e1", "timer", wait=6.0)
                    self.assertTrue(w["answered"], w)                          # 節點被平台答到了（重畫或代送 hint，都不是等逾時）
                    self.assertEqual(shows(env)[-1][1], "PA")                  # 螢幕上交付的是 pa 那頁的畫面（第一醒重畫上屏，之後不再送新圖）
                    self.assertNotEqual(shows(env)[-1][0], "app:pa")           # 而且不是 pa 送的：是平台第一醒重畫的
                    v = env.deployer.sched.view("e1/screen")
                    h = v["wake_health"]
                    self.assertEqual(h["consecutive_missed"], i, h)            # 平台代答不能把連續未答歸零（第一醒是重播、之後螢幕已是 pa 改走代送 hint，兩路都算）
                    self.assertEqual(h["answered"], 0, h)
                    self.assertIsNone(h["last_show_at"], h)                    # 平台代答不冒充 app 的新成功畫面
                    self.assertTrue(h.get("last_replay_at") or h.get("last_substitute_at"), h)
                v = env.deployer.sched.view("e1/screen")
                self.assertEqual(v["wake_warning"]["app"], "pa")
                self.assertEqual(v["wake_warning"]["consecutive_missed"], 3)
                warns = env.events("schedule_wake_warning", app="pa")
                self.assertEqual(len(warns), 1, warns)
                self.assertEqual(env.events("app_error"), [])
        run(go())


if __name__ == "__main__":
    unittest.main()
