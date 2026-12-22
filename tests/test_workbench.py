"""工作台：白話事件、輪廓圖、HTTP／SSE 介面、`weave ui` 的工作階段。"""
import asyncio
import http.client
import io
import json
import os
import shutil
import signal
import socket
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

import i18n
from cli import hubfile
from hub.control import HubControl
from scene import binding
from sim.node import SimNode
from tests.support import ROOT, build
from tests.support_async import TOKEN, HubEnv, asynctest
from workbench import boardlist, labels, narrate, outline, server
from workbench.core import Workbench
from workbench.narrate import Ctx
from tests.paths import TEST_BOARDS  # noqa: E402

EPAPER = "waveshare-esp32-s3-epaper-1.54g"
C6 = "waveshare-esp32-c6-touch-lcd-1.83"
SPEC_EPAPER = {"width": 200, "height": 200, "palette": ["white", "black", "red", "yellow"],
               "font_tiers": ["small", "medium", "large"], "max_elements": 40, "max_mask_bytes": 5000,
               "refresh": "slow", "sleepy": False}


def ev(n, _ev, **kw):
    d = {"n": n, "t": float(n), "ev": _ev, "node_id": "0x1"}
    d.update(kw)
    return d


def line(e, ctx=None):
    return narrate.narrate(e, ctx or Ctx(1000.0))


def zh(it):
    """The same sentence in Traditional Chinese (the item's text is English; the page asks for its own language)."""
    return narrate.render(it, "zh-TW")


class NarrateTests(unittest.TestCase):
    def test_accepted_show(self):
        it = line(ev(1, "rpc_reply", caller="app:comfort", target="epaper", method="show", cap="screen", ok=True,
                     result={"ok": True}, hub_rpc=7))
        self.assertEqual(it["text"], "comfort asked epaper to show a new picture: done")
        self.assertEqual(zh(it), "comfort 請 epaper 顯示新畫面 → 成功")
        self.assertEqual((it["lvl"], it["main"], it["app"], it["nodes"], it["rejected"]), ("ok", True, "comfort", ["epaper"], None))
        self.assertEqual(it["wall"], 1001.0)

    def test_rejected_show_names_the_element_in_plain_words(self):
        it = line(ev(2, "rpc_reply", caller="app:comfort", target="電子紙", method="show", cap="screen", ok=True,
                     result={"ok": False, "error": "元素 #2：out_of_bounds（超出螢幕邊界）"}, hub_rpc=9))
        self.assertEqual(it["text"], "電子紙 refused a picture from comfort: Element 3 is outside the screen")
        self.assertEqual(zh(it), "電子紙 拒絕了 comfort 的畫面：第 3 個元素超出螢幕邊界")
        self.assertEqual((it["lvl"], it["rejected"]), ("error", 9))

    def test_button_and_sensor_and_touch(self):
        ctx = Ctx(0, lambda n, c: {"boot": "input.button", "t": "sense.temperature", "touch": "input.touch"}[c],
                  lambda n, c: "BOOT")
        click = line(ev(1, "publish", name="c6", cap="boot", data="event", value="click", status="ACCEPTED"), ctx)
        self.assertEqual((click["text"], zh(click)), ("c6 pressed BOOT", "c6 按下 BOOT"))
        down = line(ev(2, "publish", name="c6", cap="boot", data="event", value="down", status="ACCEPTED"), ctx)
        self.assertFalse(down["main"])
        temp = line(ev(3, "publish", name="e", cap="t", data="value", value=23.5, status="ACCEPTED"), ctx)
        self.assertEqual((temp["text"], zh(temp)), ("e reported temperature 23.5°C", "e 回報溫度 23.5°C"))
        bctx = Ctx(0, lambda n, c: {"batt": "sense.battery"}[c], lambda n, c: "BAT")
        batt = line(ev(5, "publish", name="e", cap="batt", data="value", value=86.0, status="ACCEPTED"), bctx)
        self.assertEqual((batt["text"], zh(batt)), ("e reported battery 86%", "e 回報電量 86%"))
        volt = line(ev(6, "publish", name="e", cap="batt", data="voltage", value=4074.0, status="ACCEPTED"), bctx)
        self.assertEqual((volt["text"], zh(volt)), ("e reported battery voltage 4074mV", "e 回報電量電壓 4074mV"))
        tap = line(ev(4, "publish", name="c6", cap="touch", data="event", value={"kind": "tap", "x": 10, "y": 20}, status="ACCEPTED"), ctx)
        self.assertIn("(10, 20)", tap["text"])
        self.assertIn("（10, 20）", zh(tap))

    def test_errors_are_errors_and_noise_is_detail(self):
        self.assertEqual(line(ev(1, "app_error", app="comfort", where="load", msg="boom"))["lvl"], "error")
        loaded = line(ev(1, "app_error", app="comfort", where="load", msg="boom"))
        self.assertIn("while loading", loaded["text"])
        self.assertIn("載入時", zh(loaded))
        self.assertEqual(line(ev(2, "bind_failed", app="x", need="s", kind="display.scene"))["lvl"], "error")
        for name in ("link_up", "directory", "subscribe", "deliver", "rpc_request"):
            st = "forwarded" if name == "rpc_request" else "ACCEPTED"
            self.assertFalse(line(ev(3, name, name="x", method="snapshot", target="e", caller="x", status=st))["main"], name)
        bad = line(ev(3, "subscribe", name="x", source="y", status="NOT_AUTHORIZED", why="權限"))
        self.assertTrue(bad["main"] and bad["lvl"] == "error")
        denied = line(ev(4, "perm", subject="app:x", category="control", decision="deny", mode="ask"))
        self.assertTrue(denied["main"])
        self.assertEqual(denied["lvl"], "error")

    def test_failed_rpc_keeps_only_the_human_sentence(self):
        it = line(ev(5, "rpc_request", caller="app:a", target="e", method="show", status="failed",
                     error="permission_denied: 權限類別「控制輸出」目前不允許"))
        self.assertEqual(it["text"], "a called show on e: failed (權限類別「控制輸出」目前不允許)")      # the reason is the Hub's own sentence
        self.assertEqual(zh(it), "a 呼叫 e 的 show 失敗：權限類別「控制輸出」目前不允許")

    def test_app_control_and_reload(self):
        reload_ = line(ev(1, "app_reload", app="comfort", files=["main.lua"]))
        self.assertIn("Files of comfort changed (main.lua)", reload_["text"])
        self.assertIn("檔案有變動（main.lua）", zh(reload_))
        auto = line(ev(2, "app_control", app="comfort", action="restart", reason="檔案有變動"))
        self.assertFalse(auto["main"])
        manual = line(ev(3, "app_control", app="comfort", action="stop", reason="手動停止"))
        self.assertTrue(manual["main"])
        self.assertEqual((manual["text"], zh(manual)), ("You stopped comfort (手動停止)", "你停止 comfort（手動停止）"))

    def test_renderer_wording_inside_app_logs_is_normalised(self):
        it = line(ev(1, "app_log", app="a", msg="螢幕 c6 拒絕了場景： 元素 #2：out_of_bounds（超出螢幕邊界）"))
        self.assertIn("Element 3 is outside the screen", it["text"])
        self.assertIn("第 3 個元素超出螢幕邊界", zh(it))
        self.assertNotIn("#2", it["text"])
        self.assertNotIn("#2", zh(it))

    def test_same_event_same_sentence(self):
        e = ev(1, "manifest", name="epaper", board="b", boot_id="x", caps=[{"id": "s", "kind": "display.scene"}, {"id": "sim", "kind": "sim.control"}])
        self.assertEqual(line(e)["text"], line(e)["text"])
        self.assertEqual(line(e)["text"], "epaper connected, with Screen")
        self.assertEqual(zh(line(e)), "epaper 連線了，有 螢幕")


class OutlineAndDesignTests(unittest.TestCase):
    SCENE = {"background": "white", "elements": [
        {"kind": "text", "x": 4, "y": 4, "text": "ok", "tier": "small", "color": "black"},
        {"kind": "rect", "x": 150, "y": 150, "w": 80, "h": 20, "color": "red", "filled": True}]}

    def test_outline_png_and_legend(self):
        png, info = outline.describe(SPEC_EPAPER, self.SCENE)
        im = Image.open(io.BytesIO(png))
        self.assertGreater(im.width, 200)
        self.assertEqual((info["first_bad"], info["bad_count"]), (2, 1))
        self.assertTrue(info["elements"][1]["outside"])
        self.assertEqual(info["elements"][1]["reason"], "is outside the screen")
        _, info_zh = outline.describe(SPEC_EPAPER, self.SCENE, "zh-TW")
        self.assertEqual((info_zh["elements"][1]["reason"], info_zh["elements"][1]["kind_label"]), ("超出螢幕邊界", "方塊"))
        self.assertIn(outline.BAD_RGB, set(im.convert("RGB").getdata()))       # 出錯的元素用紅框標出

    def test_a_refused_colour_is_named_with_the_colours_the_screen_has(self):
        spec = dict(SPEC_EPAPER, palette=["black", "white"])
        sc = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 9, "h": 9, "color": "red", "filled": True}]}
        self.assertEqual(outline.describe(spec, sc)[1]["elements"][0]["reason"], "uses red, a color this screen does not have; it has only black, white")
        self.assertEqual(outline.describe(spec, sc, "zh-TW")[1]["elements"][0]["reason"], "用了「紅」，這塊螢幕沒有這個顏色，只有：黑、白")
        many = dict(spec, palette=["black", "white"] + ["c%d" % i for i in range(9)])                                # a long palette is not written out
        self.assertEqual(i18n.text(labels.reject_tr(0, "unknown_color", sc, many), "zh-TW"), "第 1 個元素用了「紅」，這塊螢幕沒有這個顏色")
        self.assertEqual(i18n.text(labels.reject_tr(0, "unknown_color"), "zh-TW"), "第 1 個元素用了這塊螢幕沒有的顏色")      # the scene is not known
        self.assertEqual(i18n.text(labels.rule_of("bad_background", {"background": "blue"}, spec, 0), "zh-TW"), "背景用了「藍」，這塊螢幕沒有這個顏色，只有：黑、白")

    def test_the_outline_can_be_read(self):
        def lum(rgb):
            c = [x / 255 / 12.92 if x / 255 <= .03928 else ((x / 255 + .055) / 1.055) ** 2.4 for x in rgb]
            return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]

        def contrast(a, b):
            hi, lo = sorted((lum(a), lum(b)), reverse=True)
            return (hi + .05) / (lo + .05)
        paper = outline.COLORS[binding.OUTLINE_SCREEN]
        for what in (binding.OUTLINE_GHOST, binding.OUTLINE_BAD):
            self.assertGreaterEqual(contrast(outline.COLORS[what], paper), 4.5)
        for tag in (outline.TAG_OK, outline.BAD_RGB):
            self.assertGreaterEqual(contrast(outline.TAG_INK, tag), 4.5)

    def test_outline_accepts_trace_style_masks(self):
        sc = {"background": "white", "elements": [{"kind": "mask", "x": 0, "y": 0, "w": 16, "h": 4, "color": "black",
                                                   "bits": {"bytes": 8}}]}
        _, info = outline.describe(SPEC_EPAPER, sc)
        self.assertEqual(info["bad_count"], 0)

    def test_board_list_has_every_board_with_screen_summary(self):
        ids = {b["id"]: b for b in boardlist.board_list(TEST_BOARDS)}
        self.assertEqual(ids[EPAPER]["screen"]["width"], 200)
        self.assertIsNone(ids["host-services"]["screen"])


# ---------------------------------------------------------------------------------------------- 整合

LUA_SHOW = '''local weave = require "weave"
local screens = weave.need("s")
for _, s in ipairs(screens) do
  local w = s.spec.width
  s:show({ background = "white", elements = {
    { kind = "text", x = 4, y = 4, text = "%s", tier = "small", color = "black" },
    { kind = "rect", x = w - 10, y = 30, w = 40, h = 10, color = "black", filled = true } } })
end
'''
LUA_GOOD = '''local weave = require "weave"
local screens = weave.need("s")
local btn = weave.need("b")
local n = 0
local function draw()
  for _, s in ipairs(screens) do
    s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "page " .. n, tier = "medium", color = "black" } } })
  end
end
for _, b in ipairs(btn or {}) do
  b:on("event", function(ev) if ev == "click" then n = n + 1 draw() end end)
end
draw()
'''


def write_app(root, name, lua, extra=""):
    d = Path(root) / name
    d.mkdir()
    (d / "app.toml").write_text('id = "%s"\nsummary = "測試"\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'
                                '[needs.b]\nkind = "input.button"\ncount = "all"\noptional = true\n%s' % (name, extra), encoding="utf-8")
    (d / "main.lua").write_text(lua, encoding="utf-8")
    return d


class Http:
    def __init__(self, port, host="127.0.0.1"):
        self.port, self.host = port, host

    def _do(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if body is not None:
            h.setdefault("Content-Type", "application/json")
            h.setdefault("X-Weave-Wb", "1")
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    async def get(self, path, headers=None):
        return await asyncio.to_thread(self._do, "GET", path, None, headers)

    async def gj(self, path):
        st, data = await self.get(path)
        return st, json.loads(data)

    async def post(self, path, body, headers=None):
        st, data = await asyncio.to_thread(self._do, "POST", path, body, headers)
        try:
            return st, json.loads(data)
        except ValueError:
            return st, data


class WbCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    async def boot(self, env, apps=(), watch=False):
        self.ctl = HubControl(env.hub, self.tmp, watch=watch, poll=0.05, quiet=0.1)
        info = {"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}
        self.wb = Workbench(info, TEST_BOARDS)
        await self.wb.start()
        self.srv = server.build(self.wb)
        await self.srv.start()
        self.http = Http(self.srv.port)
        env.clients.append(self.wb.client)
        self.env = env
        self.addCleanup(lambda: None)
        return self

    async def shutdown(self):
        await self.srv.stop()
        await self.wb.stop()
        await self.ctl.shutdown()

    async def until(self, fn, timeout=8.0):
        end = time.monotonic() + timeout
        while True:
            v = await fn() if asyncio.iscoroutinefunction(fn) else fn()
            if v:
                return v
            if time.monotonic() > end:
                raise AssertionError("等不到條件成立")
            await asyncio.sleep(0.05)


class WorkbenchServerTests(WbCase):
    async def scenario(self, env, fn):
        await self.boot(env)
        try:
            await fn()
        finally:
            await self.shutdown()

    @asynctest
    async def test_screens_come_from_the_node_and_follow_button_presses(self, env):
        write_app(self.tmp, "pager", LUA_GOOD)
        for b, n in ((EPAPER, "epaper"), (C6, "c6")):
            node = SimNode(b, n, TOKEN)
            await node.connect("127.0.0.1", env.hub.port)
            env.clients.append(node.client)

        async def go():
            await self.http.post("/api/app", {"id": "pager", "action": "start"})

            async def two():
                st, s = await self.http.gj("/api/state")
                return all(n["screens"][0]["app"] == "pager" for n in s["nodes"] if n["screens"]) and s["nodes"] and s
            s = await self.until(two)
            by = {n["name"]: n for n in s["nodes"]}
            self.assertEqual((by["epaper"]["mode"], by["epaper"]["online"]), ("sim", True))
            st, png = await self.http.get("/api/screen/epaper/screen.png")
            self.assertEqual(st, 200)
            self.assertEqual(Image.open(io.BytesIO(png)).size, (200, 200))
            # 讀回的圖和節點自己回報的雜湊一致（證據是節點即時讀回的，不是工作台畫的）
            snap = await self.wb.client.rpc(self.wb.node_id("epaper"), "screen", "snapshot", {})
            sc = self.wb.screens[("epaper", "screen")]
            self.assertEqual(sc.last.sha, snap["sha256"])
            self.assertTrue(by["epaper"]["screens"][0]["readback_ok"])
            v0 = {k: by[k]["screens"][0]["ver"] for k in by}
            st, r = await self.http.post("/api/inject", {"node": "c6", "cap": "boot", "value": "click"})
            self.assertEqual((st, r["ok"]), (200, True))

            async def changed():
                st, s2 = await self.http.gj("/api/state")
                m = {n["name"]: n for n in s2["nodes"]}
                return all(m[k]["screens"][0]["ver"] > v0[k] for k in v0)
            await self.until(changed)
            frames = (await self.http.gj("/api/node/epaper"))[1]["frames"]["screen"]
            self.assertGreaterEqual(len(frames), 2)
            self.assertEqual(len({f["i"] for f in frames}), len(frames))
            st, old = await self.http.get("/api/screen/epaper/screen/%d.png" % frames[0]["i"])
            self.assertEqual(st, 200)
        await self.scenario(env, go)

    @asynctest
    async def test_rejected_scene_shows_up_with_outline(self, env):
        node = SimNode(EPAPER, "epaper", TOKEN)
        await node.connect("127.0.0.1", env.hub.port)
        env.clients.append(node.client)
        write_app(self.tmp, "bad", LUA_SHOW % "hi")

        async def go():
            await self.http.post("/api/app", {"id": "bad", "action": "start"})

            async def item():
                st, t = await self.http.gj("/api/timeline?limit=500")
                return next((i for i in t["items"] if i["rejected"] is not None), None)
            it = await self.until(item)
            self.assertEqual(it["text"], "epaper refused a picture from bad: Element 2 is outside the screen")
            self.assertEqual(it["lvl"], "error")
            st, t_zh = await self.http.gj("/api/timeline?limit=500&lang=zh-TW")             # the same sentence in the page's language
            self.assertEqual(next(i for i in t_zh["items"] if i["n"] == it["n"])["text"], "epaper 拒絕了 bad 的畫面：第 2 個元素超出螢幕邊界")
            st, r_zh = await self.http.gj("/api/rejected/%d?lang=zh-TW" % it["rejected"])
            self.assertEqual(r_zh["info"]["elements"][1]["reason"], "超出螢幕邊界")
            st, r = await self.http.gj("/api/rejected/%d" % it["rejected"])
            self.assertEqual((st, r["info"]["first_bad"], r["app"], r["node"]), (200, 2, "bad", "epaper"))
            st, png = await self.http.get(r["png"])
            self.assertEqual(st, 200)
            self.assertGreater(Image.open(io.BytesIO(png)).width, 200)
            st, raw = await self.http.gj("/api/event/%d" % it["n"])
            self.assertEqual(raw["ev"], "rpc_reply")
            st, d = await self.http.gj("/api/app/bad")
            self.assertFalse(d["shows"][-1]["ok"])
            self.assertEqual(d["shows"][-1]["rejected"], it["rejected"])
            self.assertEqual(d["app"]["state"], "running")

            async def has_err():
                return (await self.http.gj("/api/app/bad"))[1]["app"].get("last_error")
            err = await self.until(has_err)                       # 被螢幕拒絕的畫面也算這個小專案的最近一次錯誤
            self.assertEqual(err["msg"], "epaper refused its picture: Element 2 is outside the screen")
            st, d_zh = await self.http.gj("/api/app/bad?lang=zh-TW")
            self.assertEqual(d_zh["app"]["last_error"]["msg"], "epaper 拒絕了它的畫面：第 2 個元素超出螢幕邊界")
        await self.scenario(env, go)

    @asynctest
    async def test_sse_pushes_timeline_and_nodes(self, env):
        node = SimNode(EPAPER, "epaper", TOKEN)
        await node.connect("127.0.0.1", env.hub.port)
        env.clients.append(node.client)

        async def go():
            r, w = await asyncio.open_connection("127.0.0.1", self.srv.port)
            w.write(b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            await w.drain()
            buf = b""

            async def read_until(marker, timeout=6):
                nonlocal buf
                end = time.monotonic() + timeout
                while marker not in buf:
                    left = end - time.monotonic()
                    if left <= 0:
                        raise AssertionError("SSE 沒等到 %r：%r" % (marker, buf[-300:]))
                    buf += await asyncio.wait_for(r.read(65536), left)
            await read_until(b"event: hello")
            await self.http.post("/api/inject", {"node": "epaper", "cap": "temp", "value": 22.5})
            await read_until(b"event: timeline")
            await read_until(b"reported temperature 22.5")
            w.close()
            await w.wait_closed()
        await self.scenario(env, go)

    @asynctest
    async def test_add_and_remove_sim_nodes(self, env):
        async def go():
            st, r = await self.http.post("/api/sim/add", {"board": C6, "name": "手機板"})
            self.assertEqual((st, r["name"]), (200, "手機板"))
            st, s = await self.http.gj("/api/state")
            self.assertEqual([n["name"] for n in s["nodes"]], ["手機板"])
            self.assertTrue(s["nodes"][0]["removable"])
            st, r = await self.http.post("/api/sim/add", {"board": C6, "name": "手機板"})
            self.assertEqual(st, 409)
            st, r = await self.http.post("/api/sim/add", {"board": "no-such-board"})
            self.assertEqual(st, 400)
            st, s = await self.http.gj("/api/state")
            st, r = await self.http.post("/api/sim/remove", {"name": "手機板"})
            self.assertEqual(st, 200)
            st, s = await self.http.gj("/api/state")
            self.assertEqual(s["nodes"], [])
            st, r = await self.http.post("/api/sim/remove", {"name": "手機板"})
            self.assertEqual(st, 409)
        await self.scenario(env, go)

    @asynctest
    async def test_only_sim_nodes_can_be_injected(self, env):
        from tests.support_async import screen_decl
        real = await env.client("realboard", [screen_decl("screen")])       # 沒有 sim.control：當作真機

        async def go():
            st, s = await self.http.gj("/api/state")
            n = s["nodes"][0]
            self.assertEqual((n["name"], n["mode"]), ("realboard", "real"))
            st, r = await self.http.post("/api/inject", {"node": "realboard", "cap": "screen", "value": 1})
            self.assertEqual(st, 409)
            self.assertIn("physical device", r["error"])
            st, r = await self.http.post("/api/inject?lang=zh-TW", {"node": "realboard", "cap": "screen", "value": 1})
            self.assertIn("實體裝置", r["error"])
        await self.scenario(env, go)

    @asynctest
    async def test_offline_node_stays_listed_as_offline(self, env):
        node = SimNode(EPAPER, "epaper", TOKEN)
        await node.connect("127.0.0.1", env.hub.port)

        async def go():
            await self.until(lambda: self.wb.nodes.get("epaper"))
            await node.close()

            async def off():
                st, s = await self.http.gj("/api/state")
                return s["nodes"] and s["nodes"][0]["online"] is False
            await self.until(off)
        await self.scenario(env, go)

    @asynctest
    async def test_app_actions_and_watch_through_http(self, env):
        node = SimNode(EPAPER, "epaper", TOKEN)
        await node.connect("127.0.0.1", env.hub.port)
        env.clients.append(node.client)
        d = write_app(self.tmp, "pager", LUA_GOOD)

        async def go():
            st, s = await self.http.gj("/api/state")
            self.assertEqual([(a["id"], a["state"], a["summary"]) for a in s["apps"]], [("pager", "stopped", "測試")])
            self.assertEqual((await self.http.post("/api/app", {"id": "pager", "action": "start"}))[0], 200)
            await self.until(lambda: any(a["state"] == "running" for a in self.wb.apps))
            self.assertEqual((await self.http.post("/api/app", {"id": "pager", "action": "bogus"}))[0], 400)
            self.assertEqual((await self.http.post("/api/app", {"id": "ghost", "action": "start"}))[0], 409)
            st, r = await self.http.post("/api/watch", {"on": True})
            self.assertTrue(r["on"])
            (d / "main.lua").write_text(LUA_GOOD.replace("page ", "pg "), encoding="utf-8")

            async def redrawn():
                st, t = await self.http.gj("/api/timeline?limit=500")
                return any("restarting it automatically" in i["text"] for i in t["items"])
            await self.until(redrawn)
            self.assertEqual((await self.http.post("/api/app", {"id": "pager", "action": "stop"}))[0], 200)
            await self.until(lambda: self.wb.apps and self.wb.apps[0]["state"] == "stopped")
        await self.scenario(env, go)

    @asynctest
    async def test_language_follows_the_request(self, env):
        node = SimNode(EPAPER, "epaper", TOKEN)
        await node.connect("127.0.0.1", env.hub.port)
        env.clients.append(node.client)

        async def go():
            st, en = await self.http.get("/i18n/en.json")
            st2, zh = await self.http.get("/i18n/zh-TW.json")
            self.assertEqual((st, st2), (200, 200))
            en, zh = json.loads(en), json.loads(zh)
            self.assertEqual((en["nav.devices"], zh["nav.devices"]), ("Devices", "裝置"))
            self.assertFalse([k for k in en if k.startswith("cli.")])                      # the command line's words stay out of the browser
            self.assertEqual((await self.http.get("/i18n/xx.json"))[0], 404)
            # the browser says its language with ?lang=, X-Weave-Lang or Accept-Language; English when it says nothing
            st, r = await self.http.post("/api/inject", {"node": "nobody", "cap": "x", "value": 1})
            self.assertEqual(r["error"], "nobody is not online right now")
            st, r = await self.http.post("/api/inject", {"node": "nobody", "cap": "x", "value": 1}, {"X-Weave-Lang": "zh-TW"})
            self.assertEqual(r["error"], "nobody 現在不在線上")
            st, r = await self.http.post("/api/inject", {"node": "nobody", "cap": "x", "value": 1}, {"Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"})
            self.assertEqual(r["error"], "nobody 現在不在線上")
            st, r = await self.http.post("/api/inject?lang=en", {"node": "nobody", "cap": "x", "value": 1}, {"Accept-Language": "zh-TW"})
            self.assertEqual(r["error"], "nobody is not online right now")               # ?lang= beats the header
            st, s_en = await self.http.gj("/api/state")
            st, s_zh = await self.http.gj("/api/state?lang=zh-TW")
            self.assertEqual((s_en["lang"], s_zh["lang"]), ("en", "zh-TW"))
            cap_kinds = {c["kind"] for c in s_en["nodes"][0]["caps"]}
            self.assertIn("display.scene", cap_kinds)
            self.assertNotIn("kind_zh", s_en["nodes"][0]["caps"][0])                         # no words in the node data: the page translates by kind
        await self.scenario(env, go)

    @asynctest
    async def test_the_design_check_page_is_gone(self, env):
        async def go():
            self.assertEqual((await self.http.post("/api/design", {"scene": "{}", "boards": [C6]}))[0], 404)
            js = (ROOT / "workbench" / "static" / "app.js").read_text(encoding="utf-8")
            self.assertNotIn("nav.design", js)
            self.assertIn("location.replace('#/')", js)              # an old bookmark of the page goes home
        await self.scenario(env, go)

    @asynctest
    async def test_guards_against_other_websites(self, env):
        async def go():
            self.assertEqual((await self.http.get("/api/state", {"Host": "evil.example.com"}))[0], 403)      # DNS rebinding
            self.assertEqual((await self.http.get("/api/state", {"Host": "localhost:1"}))[0], 200)
            self.assertEqual((await self.http.get("/api/state", {"Host": ".".join(("100", "64", "1", "2")) + ":8080"}))[0], 200)       # Tailscale 位址
            def raw_post(headers):
                c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
                c.request("POST", "/api/watch", body="{}", headers=headers)
                st = c.getresponse().status
                c.close()
                return st
            self.assertEqual(await asyncio.to_thread(raw_post, {"Content-Type": "application/json"}), 403)          # 沒有自訂標頭
            self.assertEqual(await asyncio.to_thread(raw_post, {"Content-Type": "application/json", "X-Weave-Wb": "1",
                                                                "Origin": "http://evil.example.com"}), 403)           # 來源不符
            self.assertEqual((await self.http.get("/../../etc/passwd"))[0], 404)
            self.assertEqual((await self.http.get("/api/nope"))[0], 404)
            st, page = await self.http.get("/")
            self.assertEqual(st, 200)
            self.assertIn("EdgeWeave".encode(), page)
        await self.scenario(env, go)

    @asynctest
    async def test_hub_without_control_still_shows_devices(self, env):
        node = SimNode(EPAPER, "epaper", TOKEN)
        await node.connect("127.0.0.1", env.hub.port)
        env.clients.append(node.client)
        wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}, TEST_BOARDS, "attached")
        await wb.start()
        srv = server.build(wb)
        await srv.start()
        try:
            http_ = Http(srv.port)
            st, s = await http_.gj("/api/state")
            self.assertFalse(s["hub"]["control"])
            self.assertEqual(s["nodes"][0]["name"], "epaper")
            st, r = await http_.post("/api/app", {"id": "x", "action": "start"})
            self.assertEqual(st, 409)
            await wb.snapshot("epaper", "screen")
            self.assertEqual((await http_.get("/api/screen/epaper/screen.png"))[0], 200)
        finally:
            await srv.stop()
            await wb.stop()


# ---------------------------------------------------------------------------------------------- weave ui（行程）

def port_open(port):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


class WeaveUiProcessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.hubfile = os.path.join(self.tmp, "hub.json")

    async def start_ui(self, *extra):
        p = await asyncio.create_subprocess_exec(
            str(ROOT / "bin" / "weave"), "--hub-file", self.hubfile, "ui", "--port", "0", *extra,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=ROOT,
            env={**os.environ, "EDGEWEAVE_LANG": "en", "EDGEWEAVE_WORKSPACE": os.path.join(self.tmp, "ws", "apps")})      # the workspace (where vibe works) is a temporary one
        out = []
        url = None
        while url is None:
            raw = await asyncio.wait_for(p.stdout.readline(), 20)
            if not raw:
                raise AssertionError("weave ui 提早結束：%s" % "".join(out))
            t = raw.decode()
            out.append(t)
            if t.startswith("Workbench: "):
                url = t.split(": ", 1)[1].strip()
        while not out[-1].startswith("Ctrl-C"):              # 警告行在網址之後、Ctrl-C 提示之前
            out.append((await asyncio.wait_for(p.stdout.readline(), 10)).decode())
        return p, url, out

    async def stop_ui(self, p):
        p.send_signal(signal.SIGINT)
        await asyncio.wait_for(p.wait(), 15)

    def test_own_hub_defaults_and_clean_shutdown(self):
        async def go():
            p, url, out = await self.start_ui()
            port = int(url.rstrip("/").rsplit(":", 1)[1])
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            info_trace = os.path.join(self.tmp, "ui-trace.jsonl")
            info = hubfile.read(self.hubfile)                     # 自己起的 Hub 也寫連線資訊，bin/weave press／shot 才接得上
            http_ = Http(port)

            async def ready():
                st, s = await http_.gj("/api/state")
                return len(s["nodes"]) == 3 and all(n["screens"][0]["ver"] > 0 for n in s["nodes"] if n["screens"]) and s
            end = time.monotonic() + 15
            s = None
            while not s and time.monotonic() < end:
                s = await ready()
                await asyncio.sleep(0.2)
            self.assertTrue(s, "預設的假板子沒有畫面")
            self.assertEqual(sorted(n["name"] for n in s["nodes"]), ["c6", "epaper", "host"])
            self.assertEqual([a["state"] for a in s["apps"] if a["id"] == "comfort"], ["running"])
            self.assertEqual(s["hub"]["mode"], "own")
            # 同一個 Hub 也接得上 weave 的其他指令
            q = await asyncio.create_subprocess_exec(str(ROOT / "bin" / "weave"), "--hub-file", self.hubfile, "press", "c6", "boot",
                                                      stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=ROOT)
            o, _ = await q.communicate()
            self.assertEqual(q.returncode, 0, o.decode())
            await self.stop_ui(p)
            self.assertEqual(p.returncode, 0)
            self.assertFalse(port_open(port))
            self.assertFalse(port_open(info["port"]))
            self.assertFalse(os.path.exists(self.hubfile))
            pids = [e["pid"] for e in map(json.loads, open(info_trace)) if e["ev"] == "app_start"]
            self.assertTrue(pids)
            for pid in pids:                                       # 小專案的行程也收乾淨了
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
        asyncio.run(go())

    def test_default_bind_is_loopback_and_non_loopback_warns(self):
        async def go():
            p, url, out = await self.start_ui("--empty", "--no-app", "--host", "0.0.0.0")
            self.assertIn("there is no login", "".join(out))
            await self.stop_ui(p)
            p, url, out = await self.start_ui("--empty", "--no-app")
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            self.assertNotIn("there is no login", "".join(out))
            await self.stop_ui(p)
        asyncio.run(go())

    def test_attaches_to_a_running_hub_and_leaves_it_alone(self):
        async def go():
            env = HubEnv(self)
            await env.__aenter__()
            ctl = HubControl(env.hub, ROOT / "examples")
            hubfile.write({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN, "pid": os.getpid()}, self.hubfile)
            node = SimNode(EPAPER, "preexisting", TOKEN)
            await node.connect("127.0.0.1", env.hub.port)
            env.clients.append(node.client)
            try:
                p, url, out = await self.start_ui()
                self.assertIn("Attached to the Hub that is already running", "".join(out))
                port = int(url.rstrip("/").rsplit(":", 1)[1])
                st, s = await Http(port).gj("/api/state")
                self.assertEqual(s["hub"]["mode"], "attached")
                self.assertEqual([n["name"] for n in s["nodes"]], ["preexisting"])      # 沒有另外塞預設板子
                self.assertIn("comfort", [a["id"] for a in s["apps"]])
                await self.stop_ui(p)
                self.assertFalse(port_open(port))
                self.assertTrue(os.path.exists(self.hubfile))                          # 不是它起的，不動
                self.assertTrue(port_open(env.hub.port))
                self.assertIn("preexisting", [n["name"] for n in env.hub.directory.nodes.values()])
            finally:
                await ctl.shutdown()
                await env.__aexit__()
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
