import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from hub import msg
from hub.apphost import AppError, AppHost, load_app
from hub.perms import DENY
from tests.fake_device.node import FakeDevice
from tests.support import ROOT, build
from tests.support_async import TOKEN, HubEnv, asynctest

EPAPER = "waveshare-esp32-s3-epaper-1.54g"
C6 = "waveshare-esp32-c6-touch-lcd-1.83"


def make_app(tmp, toml, lua, name="t"):
    d = Path(tmp) / name
    d.mkdir()
    (d / "app.toml").write_text(toml, encoding="utf-8")
    (d / "main.lua").write_text(lua, encoding="utf-8")
    return d


async def sim(env, board, name):
    n = FakeDevice(board, name, TOKEN)
    await n.connect("127.0.0.1", env.hub.port)
    env.clients.append(n.client)
    return n


async def wait_for(pred, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("等不到條件成立")
        await asyncio.sleep(0.03)


TOML_SCREEN = 'id = "t"\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'


class AppTomlTests(unittest.TestCase):
    def check_bad(self, toml, word):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            app = make_app(d, toml, "")
            with self.assertRaises(AppError) as cm:
                load_app(app)
            self.assertIn(word, str(cm.exception))

    def test_validation(self):
        self.addCleanup(msg.reset, msg.use("zh-TW"))
        self.check_bad('id = "x"\n[needs.a]\nkind = "teleport"\n', "不在契約")
        self.check_bad('id = "x"\n[needs.a]\nkind = "display.scene"\ncount = "many"\n', "count")
        self.check_bad('id = "x"\n[needs.a]\nkind = "display.scene"\nbogus = 1\n', "不認得")
        self.check_bad('id = "bad id!"\n', "id")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            with self.assertRaises(AppError):
                load_app(Path(d))            # 沒有 app.toml

    def test_the_apps_own_version_is_optional_text(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            self.assertEqual(load_app(make_app(d, 'version = " 1.3 "\n' + TOML_SCREEN, ""))["version"], "1.3")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            self.assertIsNone(load_app(make_app(d, TOML_SCREEN, ""))["version"])
        self.check_bad('version = 3\n' + TOML_SCREEN, "version")                 # a number is not a version text
        self.check_bad('version = ""\n' + TOML_SCREEN, "version")
        self.check_bad('version = "%s"\n' % ("9" * 25) + TOML_SCREEN, "version")

    def test_comfort_declares_what_the_spec_says(self):
        a = load_app(ROOT / "examples" / "comfort")
        n = a["needs"]
        self.assertEqual((n["screen"]["kind"], n["screen"]["count"], n["screen"]["optional"]), ("display.scene", "all", False))
        self.assertEqual((n["temp"]["kind"], n["temp"]["count"], n["temp"]["optional"]), ("sense.temperature", "one", False))
        self.assertEqual((n["humidity"]["kind"], n["humidity"]["optional"]), ("sense.humidity", True))
        self.assertEqual((n["buttons"]["kind"], n["buttons"]["count"], n["buttons"]["optional"]), ("input.button", "all", True))
        self.assertEqual((n["text"]["kind"], n["text"]["optional"]), ("raster.text", True))


class BindingTests(unittest.TestCase):
    @asynctest
    async def test_required_missing_fails_and_traces(self, env):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, ""))
            with self.assertRaises(AppError):
                await host.start()
            self.assertTrue(env.trace.find("bind_failed", need="s"))
            self.assertIsNone(host.proc)

    @asynctest
    async def test_one_with_multiple_candidates_picks_lowest_id_and_says_so(self, env):
        a = await sim(env, EPAPER, "a")
        b = await sim(env, EPAPER, "b")
        toml = 'id = "t"\n[needs.temp]\nkind = "sense.temperature"\ncount = "one"\n'
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, toml, 'local weave = require "weave"\nweave.log(weave.need("temp").node)'))
            await host.start()
            ev = env.trace.find("bind", need="temp")[0]
            lowest = min((a, b), key=lambda n: n.client.node_id)
            self.assertTrue(ev["multiple_candidates"])
            self.assertEqual(ev["bound"], ["%s/temp" % lowest.name])
            self.assertEqual(sorted(ev["candidates"]), ["a/temp", "b/temp"])
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], lowest.name)
            await host.stop()

    @asynctest
    async def test_optional_missing_is_nil_and_where_filters(self, env):
        await sim(env, EPAPER, "e")
        await sim(env, C6, "c")
        toml = ('id = "t"\n[needs.tall]\nkind = "display.scene"\ncount = "all"\nwhere = { height = { min = 250 } }\n'
                '[needs.led]\nkind = "actuator.led"\noptional = true\n')
        lua = ('local weave = require "weave"\nlocal t = weave.need("tall")\n'
               'weave.log(#t, t[1].node, tostring(weave.need("led")))')
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, toml, lua))
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], "1 c nil")
            await host.stop()


class RunTests(unittest.TestCase):
    @asynctest
    async def test_show_ok_and_node_rejection_reaches_the_app_and_trace(self, env):
        e = await sim(env, EPAPER, "e")
        lua = '''local weave = require "weave"
          local s = weave.need("s")[1]
          local good = s:show({ background = "white", elements = { { kind = "rect", x = 0, y = 0, w = 10, h = 10, color = "red", filled = true } } })
          local bad = s:show({ background = "white", elements = { { kind = "text", x = 0, y = 0, text = "a\\xe2\\x80\\x93b", tier = "small", color = "black" } } })
          weave.log(tostring(good.ok), tostring(bad.ok), bad.error)'''
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua))
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], "true false 元素 #0：glyph_missing（字符不在該字級的度量表內（缺字））")
            replies = env.trace.find("rpc_reply", method="show")
            self.assertEqual([r["result"]["ok"] for r in replies], [True, False])
            self.assertEqual(e.providers["screen"].shown, True)
            await host.stop()

    @asynctest
    async def test_data_subscription_delivers_values_and_retained_value(self, env):
        e = await sim(env, EPAPER, "e")
        await e.inject("temp", 20.5)               # app 啟動前就發布過
        toml = 'id = "t"\n[needs.temp]\nkind = "sense.temperature"\n'
        lua = 'local weave = require "weave"\nweave.need("temp"):on("value", function(v) weave.log("v", v) end)'
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, toml, lua))
            await host.start()
            await wait_for(lambda: len(env.trace.find("app_log")) >= 1)
            await e.inject("temp", 21.0)
            await wait_for(lambda: len(env.trace.find("app_log")) >= 2)
            self.assertEqual([x["msg"] for x in env.trace.find("app_log")], ["v 20.5", "v 21.0"])
            await host.stop()

    @asynctest
    async def test_permission_denied_reaches_the_app(self, env):
        await sim(env, EPAPER, "e")
        env.hub.policy.set("control", DENY)
        lua = '''local weave = require "weave"
          local r = weave.need("s")[1]:show({ background = "white", elements = {} })
          weave.log(tostring(r.ok), r.error)'''
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua))
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertTrue(env.trace.find("app_log")[0]["msg"].startswith("false permission_denied"))
            perm = env.trace.find("perm", subject="app:t", category="control")
            self.assertTrue(perm and perm[0]["decision"] == "deny")
            await host.stop()

    @asynctest
    async def test_lua_errors_and_crashes_do_not_hurt_the_hub(self, env):
        e = await sim(env, EPAPER, "e")
        toml = 'id = "t"\n[needs.temp]\nkind = "sense.temperature"\n'
        lua = '''local weave = require "weave"
          weave.need("temp"):on("value", function(v) error("kaboom " .. v) end)
          local x = nil
          weave.log("before")
          x.y = 1'''
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, toml, lua))
            await host.start()
            await wait_for(lambda: env.trace.find("app_error"))
            await e.inject("temp", 5.0)
            await wait_for(lambda: len(env.trace.find("app_error")) >= 2)
            msgs = " ".join(x["msg"] for x in env.trace.find("app_error"))
            self.assertIn("kaboom", msgs)
            self.assertIn("index a nil value", msgs)
            await host.stop()
            self.assertEqual(host.proc.returncode, 0)
            self.assertTrue(e.client.sess is not None)

    @asynctest
    async def test_app_process_killed_is_traced_and_hub_survives(self, env):
        await sim(env, EPAPER, "e")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, 'local weave = require "weave"\nweave.log("hi")'))
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            host.proc.kill()
            await asyncio.wait_for(host.exited.wait(), 3)
            ev = env.trace.find("app_exit")[0]
            self.assertNotEqual(ev["code"], 0)
            self.assertTrue(env.trace.find("app_down"))
            self.assertEqual(len(env.hub.directory.nodes), 1)

    async def with_runtime(self, env, code, then):
        """An app whose runtime is a program of this test, next to one that works; `then(host)` runs while both do, and the other one must still be heard after it."""
        await sim(env, EPAPER, "e")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            rt = Path(d) / "rt"
            rt.write_text("#!%s -S\nimport sys, time\n%s\n" % (sys.executable, code), encoding="utf-8")
            rt.chmod(0o755)
            other = AppHost(env.hub, make_app(d, TOML_SCREEN.replace('"t"', '"other"'), 'local weave = require "weave"\nweave.every(1, function() weave.log("tick") end)', "other"), virtual_clock=True)
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, ""), rt_path=rt)
            await other.start()
            await host.start()
            try:
                await then(host)
                other.advance(1)
                await wait_for(lambda: [x for x in env.trace.find("app_log") if x["app"] == "other"])
                self.assertIsNone(other.proc.returncode)
            finally:
                for h in (host, other):
                    await h.stop()

    @asynctest
    async def test_a_line_that_is_too_long_ends_that_app_and_says_so(self, env):
        async def then(host):
            await asyncio.wait_for(host.exited.wait(), 20)
            self.assertIsNotNone(host.proc.returncode)                             # no process is left that nobody reads
            said = [x["msg"] for x in env.trace.find("app_error") if x["app"] == "t"]
            self.assertEqual(len(said), 1, said)
            self.assertIn("64 MB", said[0])
            (end,) = [x for x in env.trace.find("app_exit") if x["app"] == "t"]
            self.assertNotEqual(end["code"], 0)
            self.assertEqual(end["stderr"][-1], said[0])                           # what an install shows as the reason that its app ended (hub/deploy.py)
            self.assertFalse(host.ep.online)
        await self.with_runtime(env, "[sys.stdout.write('a' * 1048576) for _ in range(600)]; time.sleep(60)", then)

    @asynctest
    async def test_an_app_that_sends_too_much_is_told_and_stays(self, env):
        """The runtime refuses what this Hub does not read (the two limits belong together), so an app does not lose its process by it."""
        await sim(env, EPAPER, "e")
        lua = '''local weave = require "weave"
          weave.defer(function()
            local mb, all = string.rep("a", 1024 * 1024), {}
            for i = 1, 33 do all[i] = mb end
            weave.store.set("all", all)
          end)
          weave.defer(function() weave.log("still here") end)'''
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua))
            await host.start()
            await wait_for(lambda: env.trace.find("app_log") or env.trace.find("app_exit"), 15)
            self.assertEqual([x["msg"] for x in env.trace.find("app_log")], ["still here"])
            self.assertEqual(len(env.trace.find("app_error")), 1)
            self.assertIsNone(host.proc.returncode)
            await host.stop()

    @asynctest
    async def test_a_long_line_of_the_error_output_does_not_stop_the_reading_of_it(self, env):
        async def then(host):
            await asyncio.wait_for(host.exited.wait(), 20)
            (end,) = [x for x in env.trace.find("app_exit") if x["app"] == "t"]
            self.assertEqual((end["code"], end["stderr"][-1]), (3, "the reason"))
            self.assertLess(max(map(len, end["stderr"])), 10_000)
        await self.with_runtime(env, "sys.stderr.write('a' * (64 * 1024 * 1024 + 1) + '\\nthe reason\\n'); sys.stderr.flush(); sys.exit(3)", then)

    @asynctest
    async def test_node_leaving_marks_capability_offline(self, env):
        e = await sim(env, EPAPER, "e")
        c = await sim(env, C6, "c")
        lua = '''local weave = require "weave"
          local screens = weave.need("s")
          weave.sleep(0.6)
          local out = {}
          for _, s in ipairs(screens) do
            local r = s:show({ background = "white", elements = {} })
            out[#out + 1] = s.node .. ":" .. tostring(s.online) .. ":" .. tostring(r.ok)
          end
          weave.log(table.concat(out, ","))'''
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua))
            await host.start()
            await c.close()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(sorted(env.trace.find("app_log")[0]["msg"].split(",")), ["c:false:false", "e:true:true"])
            self.assertTrue(env.trace.find("app_cap_lost"))
            await host.stop()

    @asynctest
    async def test_start_when_ready_waits_for_required_caps(self, env):
        import hub.apphost as ah
        ah.debounce_default = 0.1
        try:
            lua = 'local weave = require "weave"\nweave.log("started", #weave.need("s"))'
            with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua))
                host.start_when_ready()
                await asyncio.sleep(0.3)
                self.assertIsNone(host.proc)
                await sim(env, EPAPER, "e")
                await wait_for(lambda: env.trace.find("app_log"))
                self.assertEqual(env.trace.find("app_log")[0]["msg"], "started 1")
                await host.stop()
        finally:
            ah.debounce_default = 0.6

    @asynctest
    async def test_stop_leaves_no_process(self, env):
        await sim(env, EPAPER, "e")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, "while true do end"), budget=0.2)
            await host.start()
            await asyncio.sleep(0.5)
            await host.stop()
            self.assertIsNotNone(host.proc.returncode)


class StoreTests(unittest.TestCase):
    """weave.store：app 的持久化小設定。Hub 端每個 app 一個 JSON，原子寫入，AppHost 重啟之後還在；壞檔或沒檔＝預設（空）。"""

    LUA_SET = ('local weave = require "weave"\n'
               'weave.store.set("a", 5)\nweave.store.set("flag", true)\nweave.store.set("t", { x = "中", n = { 1, 2 } })\n'
               'weave.store.set("gone", 1)\nweave.store.set("gone", nil)\nweave.log("set", weave.store.get("a"), tostring(weave.store.get("gone")))')
    LUA_GET = ('local weave = require "weave"\nlocal t = weave.store.get("t") or {}\n'
               'weave.log("got", tostring(weave.store.get("a")), tostring(weave.store.get("flag")), tostring(t.x), tostring(t.n and t.n[2]), tostring(weave.store.get("gone")))')

    @asynctest
    async def test_values_survive_an_app_host_restart_and_the_file_is_written_atomically(self, env):
        await sim(env, EPAPER, "e")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            store = Path(d) / "appdata"
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, self.LUA_SET), store_dir=store)
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], "set 5 nil")
            await host.stop()
            await env.hub.storage.settled()                                    # the storage thread writes the file in its own time
            f = store / "t.json"
            self.assertEqual(json.loads(f.read_text(encoding="utf-8")), {"a": 5, "flag": True, "t": {"n": [1, 2], "x": "中"}})
            self.assertEqual(list(store.glob("*.tmp-*")), [])            # 暫存檔已 rename 掉
            self.assertEqual(f.stat().st_mode & 0o777, 0o600)
            env.trace.events.clear()
            host2 = AppHost(env.hub, make_app(d, TOML_SCREEN, self.LUA_GET, name="t2"), store_dir=store)    # 新的 AppHost（Hub 重啟之後的樣子）
            host2.spec["id"] = "t"
            await host2.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], "got 5 true 中 2 nil")
            await host2.stop()
            self.assertEqual(env.trace.find("app_error"), [])

    @asynctest
    async def test_missing_or_corrupt_file_means_defaults_and_the_next_set_repairs_it(self, env):
        await sim(env, EPAPER, "e")
        lua = 'local weave = require "weave"\nweave.log("v", tostring(weave.store.get("a")))\nweave.store.set("a", 1)'
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            store = Path(d) / "appdata"
            store.mkdir()
            (store / "t.json").write_text("{這不是 json", encoding="utf-8")
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua), store_dir=store)
            await host.start()
            await wait_for(lambda: len(env.trace.find("app_log")) >= 2)
            self.assertIn("讀不了", env.trace.find("app_log")[0]["msg"])               # 留一筆說明
            self.assertEqual(env.trace.find("app_log")[1]["msg"], "v nil")          # 壞檔：預設值
            await host.stop()
            await env.hub.storage.settled()
            self.assertEqual(json.loads((store / "t.json").read_text(encoding="utf-8")), {"a": 1})
            (store / "t.json").write_text("[1, 2]", encoding="utf-8")                # 最外層不是物件：同樣當預設
            env.trace.events.clear()
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua, name="t3"), store_dir=store)
            host.spec["id"] = "t"
            await host.start()
            await wait_for(lambda: len(env.trace.find("app_log")) >= 2)
            self.assertEqual(env.trace.find("app_log")[1]["msg"], "v nil")
            await host.stop()
            await env.hub.storage.settled()
            (store / "t.json").unlink()                                                # 沒檔
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua, name="t4"), store_dir=store)
            host.spec["id"] = "t"
            env.trace.events.clear()
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], "v nil")
            await host.stop()

    @asynctest
    async def test_without_a_store_dir_values_live_only_in_memory(self, env):
        await sim(env, EPAPER, "e")
        lua = 'local weave = require "weave"\nweave.store.set("a", 3)\nweave.log("v", weave.store.get("a"))'
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua))
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], "v 3")
            await host.stop()
            self.assertEqual(list(Path(d).glob("**/*.json")), [])

    @asynctest
    async def test_an_unwritable_store_is_a_trace_error_and_the_app_keeps_running(self, env):
        await sim(env, EPAPER, "e")
        lua = 'local weave = require "weave"\nweave.store.set("a", 3)\nweave.log("v", weave.store.get("a"))'
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            blocker = Path(d) / "appdata"
            blocker.write_text("我是檔案不是目錄", encoding="utf-8")
            host = AppHost(env.hub, make_app(d, TOML_SCREEN, lua), store_dir=blocker)
            await host.start()
            await wait_for(lambda: env.trace.find("app_log"))
            self.assertEqual(env.trace.find("app_log")[0]["msg"], "v 3")
            await wait_for(lambda: env.trace.find("app_error"))
            self.assertIn("設定存不下來", env.trace.find("app_error")[0]["msg"])
            await host.stop()


class ReplayTests(unittest.TestCase):
    """輸入事件（觸控、實體鍵）是一下一下的事件：app 啟動時 broker 補的最後一筆舊事件不交給 app；狀態類的數據點照補。"""

    @asynctest
    async def test_a_late_app_does_not_get_the_last_button_event_but_still_gets_the_last_sensor_value(self, env):
        e = await sim(env, EPAPER, "e")
        await e.inject("boot", "click")            # app 啟動前就發生過
        await e.inject("temp", 20.5)
        toml = 'id = "t"\n[needs.b]\nkind = "input.button"\n[needs.temp]\nkind = "sense.temperature"\n'
        lua = ('local weave = require "weave"\nweave.need("b"):on("event", function(v) weave.log("button", v) end)\n'
               'weave.need("temp"):on("value", function(v) weave.log("temp", v) end)')
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            host = AppHost(env.hub, make_app(d, toml, lua))
            await host.start()
            await wait_for(lambda: len(env.trace.find("app_log")) >= 1)
            await asyncio.sleep(0.2)
            self.assertEqual([x["msg"] for x in env.trace.find("app_log")], ["temp 20.5"])       # 舊的按鍵事件沒送進來
            await e.inject("boot", "click")                                                      # 啟動之後的事件照常
            await wait_for(lambda: len(env.trace.find("app_log")) >= 4)
            self.assertEqual([x["msg"] for x in env.trace.find("app_log")][1:], ["button down", "button up", "button click"])
            await host.stop()


if __name__ == "__main__":
    unittest.main()
