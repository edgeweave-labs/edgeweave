"""hub.control：Hub 自己提供的管理介面（看 trace、管理 app、存檔就重跑）。"""
import asyncio
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from hub.client import RpcError
from hub.control import HubControl
from hub.perms import DENY
from tests.fake_device.node import FakeDevice
from tests.support import ROOT, build
from tests.support_async import TOKEN, HubEnv, asynctest

EPAPER = "waveshare-esp32-s3-epaper-1.54g"

TOML = 'id = "%s"\nsummary = "測試用的小專案"\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'
LUA = '''local weave = require "weave"
local screens = weave.need("s")
for _, s in ipairs(screens) do
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%s", tier = "small", color = "black" } } })
end
weave.log("hello %s")
'''


def make_app(root, name, word="one"):
    d = Path(root) / name
    d.mkdir()
    (d / "app.toml").write_text(TOML % name, encoding="utf-8")
    (d / "main.lua").write_text(LUA % (word, word), encoding="utf-8")
    return d


async def wait_for(pred, timeout=8.0):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("等不到條件成立")
        await asyncio.sleep(0.03)


class ControlCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    async def setup(self, env, watch=False, with_node=True):
        self.node = None
        if with_node:
            self.node = FakeDevice(EPAPER, "e", TOKEN)
            await self.node.connect("127.0.0.1", env.hub.port)
            env.clients.append(self.node.client)
        self.ctl = HubControl(env.hub, self.tmp, watch=watch, poll=0.05, quiet=0.1)
        self.tool = await env.client("tool")
        await self.tool.watch_directory()
        self.hub_id = self.tool.hub_id
        return self

    async def call(self, method, **args):
        return await self.tool.rpc(self.hub_id, "hub", method, args)

    async def screen_text_sha(self):
        return (await self.tool.rpc(self.node.client.node_id, "screen", "snapshot", {}))["sha256"]

    async def app(self, name):
        apps = (await self.call("apps_list"))["apps"]
        return next(a for a in apps if a["id"] == name)


class InfoAndTraceTests(ControlCase):
    @asynctest
    async def test_info_and_trace_since(self, env):
        await self.setup(env)
        info = await self.call("info")
        self.assertGreater(info["wall0"], 1e9)
        self.assertLessEqual(info["first"], info["last"])
        r = await self.call("trace_since", after=0, limit=3, wait=0.0)
        self.assertEqual(len(r["events"]), 3)
        self.assertEqual(r["events"][0]["n"], r["first"])
        r2 = await self.call("trace_since", after=r["events"][-1]["n"], limit=1000, wait=0.0)
        self.assertEqual(r2["events"][0]["n"], r["events"][-1]["n"] + 1)

    @asynctest
    async def test_long_poll_wakes_on_new_event_and_times_out_empty(self, env):
        await self.setup(env)
        last = (await self.call("info"))["last"]
        t0 = time.monotonic()
        r = await self.call("trace_since", after=last, limit=10, wait=0.3)
        self.assertEqual(r["events"], [])
        self.assertGreaterEqual(time.monotonic() - t0, 0.25)
        waiter = asyncio.ensure_future(self.call("trace_since", after=last, limit=10, wait=5.0))
        await asyncio.sleep(0.15)
        self.assertFalse(waiter.done())
        t0 = time.monotonic()
        env.hub.trace.emit("hello_test")
        r = await asyncio.wait_for(waiter, 2)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(r["events"][0]["ev"], "hello_test")

    @asynctest
    async def test_read_only_calls_leave_no_trace(self, env):
        """客戶端一直在輪詢：只讀的呼叫不能自己產生事件，不然會叫醒自己。"""
        await self.setup(env)
        await self.call("info")
        before = len(env.hub.trace.events)
        for _ in range(5):
            await self.call("info")
            await self.call("apps_list")
            await self.call("trace_since", after=10 ** 9, limit=5, wait=0.0)
        self.assertEqual(len(env.hub.trace.events), before)

    @asynctest
    async def test_ring_keeps_only_recent_events(self, env):
        env.hub.trace.max_events = 40
        await self.setup(env)
        for i in range(200):
            env.hub.trace.emit("noise", i=i)
        self.assertLess(len(env.hub.trace.events), 60)
        info = await self.call("info")
        self.assertGreater(info["first"], 100)
        r = await self.call("trace_since", after=0, limit=1000, wait=0.0)
        self.assertEqual(r["events"][0]["n"], info["first"])        # 被丟掉的部分，客戶端從 first 看得出來
        self.assertEqual(r["events"][-1]["n"], info["last"])

    @asynctest
    async def test_errors(self, env):
        await self.setup(env)
        with self.assertRaises(RpcError) as cm:
            await self.call("nope")
        self.assertIn("no_such_method", str(cm.exception))
        with self.assertRaises(RpcError) as cm:
            await self.tool.rpc(self.hub_id, "elsewhere", "info", {})
        self.assertIn("no_such_capability", str(cm.exception))
        with self.assertRaises(RpcError) as cm:
            await self.call("app_start")
        self.assertIn("bad_args", str(cm.exception))
        r = await self.call("app_start", id="ghost")
        self.assertFalse(r["ok"])
        self.assertIn("沒有這個 app", r["error"])

    @asynctest
    async def test_without_control_hub_target_is_offline(self, env):
        t = await env.client("tool")
        await t.watch_directory()
        with self.assertRaises(RpcError) as cm:
            await t.rpc(t.hub_id, "hub", "info", {})
        self.assertIn("offline", str(cm.exception))


class AppLifecycleTests(ControlCase):
    @asynctest
    async def test_list_start_stop(self, env):
        make_app(self.tmp, "alpha")
        await self.setup(env)
        a = await self.app("alpha")
        self.assertEqual((a["state"], a["summary"]), ("stopped", "測試用的小專案"))
        self.assertEqual(a["needs"][0]["available"], ["e/screen"])
        self.assertEqual(a["needs"][0]["bound"], [])
        r = await self.call("app_start", id="alpha")
        self.assertTrue(r["ok"])
        await wait_for(lambda: env.hub.trace.find("app_log"))
        a = await self.app("alpha")
        self.assertEqual(a["state"], "running")
        self.assertEqual(a["needs"][0]["bound"], ["e/screen"])
        r = await self.call("app_stop", id="alpha")
        self.assertTrue(r["ok"])
        a = await self.app("alpha")
        self.assertEqual(a["state"], "stopped")
        self.assertFalse(a["wanted"])

    @asynctest
    async def test_waiting_until_capability_appears(self, env):
        make_app(self.tmp, "alpha")
        await self.setup(env, with_node=False)
        await self.call("app_start", id="alpha")
        a = await self.app("alpha")
        self.assertEqual(a["state"], "waiting")
        self.assertIn("s", a["problem"])
        n = FakeDevice(EPAPER, "late", TOKEN)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        await wait_for(lambda: env.hub.trace.find("app_start"))
        self.assertEqual((await self.app("alpha"))["state"], "running")

    @asynctest
    async def test_restart_rereads_files(self, env):
        d = make_app(self.tmp, "alpha", "one")
        await self.setup(env)
        await self.call("app_start", id="alpha")
        await wait_for(lambda: env.hub.trace.find("app_log"))
        sha1 = await self.screen_text_sha()
        (d / "main.lua").write_text(LUA % ("two", "two"), encoding="utf-8")
        await asyncio.sleep(0.3)
        self.assertEqual(await self.screen_text_sha(), sha1)          # 沒開存檔重跑，改了檔也不會動
        await self.call("app_restart", id="alpha")
        await wait_for(lambda: len(env.hub.trace.find("app_log")) >= 2)
        await asyncio.sleep(0.2)
        self.assertNotEqual(await self.screen_text_sha(), sha1)

    @asynctest
    async def test_failed_app_reports_error(self, env):
        d = make_app(self.tmp, "broken")
        (d / "main.lua").write_text("this is not lua (", encoding="utf-8")
        await self.setup(env)
        await self.call("app_start", id="broken")
        await wait_for(lambda: env.hub.trace.find("app_error") or env.hub.trace.find("app_exit"))
        await asyncio.sleep(0.2)
        a = await self.app("broken")
        self.assertEqual(a["state"], "failed")
        self.assertTrue(a["last_error"]["msg"])

    @asynctest
    async def test_bad_toml_is_listed_not_fatal(self, env):
        d = make_app(self.tmp, "weird")
        (d / "app.toml").write_text('id = "weird"\n[needs.s]\nkind = "teleport"\n', encoding="utf-8")
        await self.setup(env)
        a = await self.app("weird")
        self.assertEqual(a["state"], "failed")
        self.assertIn("teleport", a["problem"])
        r = await self.call("app_start", id="weird")
        self.assertFalse(r["ok"])

    @asynctest
    async def test_mutations_need_permission_reads_do_not_trace(self, env):
        make_app(self.tmp, "alpha")
        await self.setup(env)
        env.hub.policy.set("control", DENY)
        with self.assertRaises(RpcError) as cm:
            await self.call("app_start", id="alpha")
        self.assertIn("permission_denied", str(cm.exception))
        with self.assertRaises(RpcError):
            await self.call("info")
        self.assertTrue(env.hub.trace.find("perm", decision="deny"))


class WatchTests(ControlCase):
    @asynctest
    async def test_save_reruns_the_app(self, env):
        d = make_app(self.tmp, "alpha", "one")
        await self.setup(env)
        await self.call("app_start", id="alpha")
        await wait_for(lambda: env.hub.trace.find("app_log"))
        sha1 = await self.screen_text_sha()
        self.assertTrue((await self.call("watch", on=True))["on"])
        (d / "main.lua").write_text(LUA % ("two", "two"), encoding="utf-8")
        await wait_for(lambda: env.hub.trace.find("app_reload"))
        await wait_for(lambda: len(env.hub.trace.find("app_log")) >= 2)
        await asyncio.sleep(0.2)
        self.assertNotEqual(await self.screen_text_sha(), sha1)
        self.assertEqual(env.hub.trace.find("app_reload")[0]["files"], ["main.lua"])
        self.assertEqual((await self.app("alpha"))["state"], "running")

    @asynctest
    async def test_app_with_a_submodule_runs_and_editing_the_module_reruns_it(self, env):
        """main.lua 用 require 載入子目錄的模組：app 照常跑；只改模組檔也算「檔案有變動」。"""
        d = make_app(self.tmp, "alpha", "one")
        (d / "ui").mkdir()
        (d / "ui" / "word.lua").write_text("return 'from-module-one'\n", encoding="utf-8")
        (d / "main.lua").write_text(LUA.replace('"%s"', 'require("ui.word")').replace("hello %s", "hello"), encoding="utf-8")
        await self.setup(env)
        await self.call("app_start", id="alpha")
        await wait_for(lambda: env.hub.trace.find("app_log"))
        self.assertEqual(env.hub.trace.find("app_error"), [])
        sha1 = await self.screen_text_sha()
        self.assertTrue((await self.call("watch", on=True))["on"])
        (d / "ui" / "word.lua").write_text("return 'from-module-two'\n", encoding="utf-8")
        await wait_for(lambda: env.hub.trace.find("app_reload"))
        await wait_for(lambda: len(env.hub.trace.find("app_log")) >= 2)
        await asyncio.sleep(0.2)
        self.assertNotEqual(await self.screen_text_sha(), sha1)
        self.assertEqual(env.hub.trace.find("app_reload")[0]["files"], ["ui/word.lua"])
        self.assertEqual(env.hub.trace.find("app_error"), [])

    @asynctest
    async def test_fixing_a_broken_file_brings_the_app_back(self, env):
        d = make_app(self.tmp, "alpha", "one")
        (d / "main.lua").write_text("syntax error here (", encoding="utf-8")
        await self.setup(env, watch=True)
        await self.call("app_start", id="alpha")
        await wait_for(lambda: env.hub.trace.find("app_error") or env.hub.trace.find("app_exit"))
        await asyncio.sleep(0.3)
        (d / "main.lua").write_text(LUA % ("fixed", "fixed"), encoding="utf-8")
        await wait_for(lambda: env.hub.trace.find("app_log"))
        self.assertEqual((await self.app("alpha"))["state"], "running")

    @asynctest
    async def test_stopped_app_is_not_revived_by_edits_and_watch_off_ignores_edits(self, env):
        d = make_app(self.tmp, "alpha", "one")
        await self.setup(env, watch=True)
        await self.call("app_start", id="alpha")
        await wait_for(lambda: env.hub.trace.find("app_log"))
        await self.call("app_stop", id="alpha")
        (d / "main.lua").write_text(LUA % ("two", "two"), encoding="utf-8")
        await asyncio.sleep(0.5)
        self.assertEqual((await self.app("alpha"))["state"], "stopped")
        self.assertEqual(env.hub.trace.find("app_reload"), [])

    @asynctest
    async def test_burst_of_writes_restarts_once(self, env):
        d = make_app(self.tmp, "alpha", "one")
        await self.setup(env, watch=True)
        await self.call("app_start", id="alpha")
        await wait_for(lambda: env.hub.trace.find("app_log"))
        for w in ("a", "b", "c"):
            (d / "main.lua").write_text(LUA % (w, w), encoding="utf-8")
            await asyncio.sleep(0.03)
        await wait_for(lambda: env.hub.trace.find("app_reload"))
        await asyncio.sleep(0.6)
        self.assertEqual(len(env.hub.trace.find("app_reload")), 1)


if __name__ == "__main__":
    unittest.main()
