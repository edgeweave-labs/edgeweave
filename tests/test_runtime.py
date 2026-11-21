import itertools
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import contract
from contract import cbor
from hub.apphost import _strkeys
from scene.binding import lib as scene_lib
from tests.support import ROOT, build

SPEC_E = {"width": 200, "height": 200, "palette": ["white", "black", "red", "yellow"],
          "font_tiers": ["small", "medium", "large"], "max_elements": 40, "max_mask_bytes": 5000,
          "refresh": "slow", "sleepy": False}


def cap(handle, kind, node="n", cid="c", spec=None, data=(), methods=None):
    return {"handle": handle, "node": node, "id": cid, "kind": kind, "spec": spec or {}, "data": list(data),
            "methods": methods or {}}


class RT:
    """用行式協定直接驅動 weave-rt（測試扮演 Hub）。"""

    def __init__(self, lua, init=None, budget=None, args=(), files=None, setup=None):
        """files：{相對路徑: 內容}，一起放進 app 目錄（給 require 用）；
        setup(app_dir, outer_dir)：啟動前再動手腳（符號連結等）。app 目錄是 outer_dir/app。"""
        self.tmp = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.outer_dir = Path(self.tmp.name)
        self.app_dir = self.outer_dir / "app"
        self.app_dir.mkdir()
        p = self.app_dir / "main.lua"
        p.write_text(lua, encoding="utf-8")
        for rel, body in (files or {}).items():
            f = self.app_dir / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(body, encoding="utf-8")
        if setup:
            setup(self.app_dir, self.outer_dir)
        args = [str(build("build/weave-rt")), str(p)] + (["--budget", str(budget)] if budget else []) + list(args)
        self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._buf = b""
        self.metrics = scene_lib().all_metrics()
        if init is not False:
            self.send(dict({"op": "init", "app": "t", "needs": {}, "metrics": self.metrics}, **(init or {})))

    def send(self, msg):
        self.p.stdin.write(cbor.dumps(msg).hex().encode() + b"\n")
        self.p.stdin.flush()

    def recv(self, timeout=3.0):
        import os
        import select
        end = time.monotonic() + timeout
        while b"\n" not in self._buf:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("weave-rt 沒有在時限內送出訊息")
            r, _, _ = select.select([self.p.stdout], [], [], left)
            if r:
                chunk = os.read(self.p.stdout.fileno(), 1 << 20)
                if not chunk:
                    raise EOFError("weave-rt 結束了")
                self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        m = _strkeys(cbor.loads(bytes.fromhex(line.decode().strip())))
        if isinstance(m.get("op"), bytes):
            m["op"] = m["op"].decode()
        return m

    def recv_until(self, op, timeout=3.0, **match):
        end = time.monotonic() + timeout
        while True:
            m = self.recv(max(0.01, end - time.monotonic()))
            if m.get("op") == op and all(m.get(k) == v for k, v in match.items()):
                return m

    def logs(self, n, timeout=3.0):
        return [self.recv_until("log", timeout)["msg"].decode() for _ in range(n)]

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(3)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.p.stdout.close()
        self.p.stderr.close()
        self.tmp.cleanup()


class RuntimeCase(unittest.TestCase):
    def rt(self, lua, **kw):
        r = RT(lua, **kw)
        self.addCleanup(r.close)
        return r


class SandboxTests(RuntimeCase):
    def test_forbidden_libraries_are_absent(self):
        r = self.rt('''local weave = require "weave"
          local names = {"io","os","debug","package","utf8","dofile","loadfile","load","loadstring","collectgarbage","require_x"}
          for _, n in ipairs(names) do weave.log(n, type(_G[n])) end
          weave.log("have", type(string), type(table), type(math), type(coroutine), type(weave.log))
          weave.log("rawgetG", tostring(rawget(_G, "io")))''')
        out = r.logs(13)
        for line in out[:11]:
            self.assertTrue(line.endswith("nil"), line)
        self.assertEqual(out[11], "have table table table table function")

    def test_require_does_not_reach_host_libs(self):   # require "os" 不是載入內建庫：只找 app 目錄裡的 os.lua
        r = self.rt('''local ok, err = pcall(require, "os")
          local weave = require "weave"
          weave.log(tostring(ok), tostring(err))
          local ok2, e2 = pcall(function() return io.open("/etc/passwd") end)
          weave.log(tostring(ok2))
          local ok3 = pcall(function() os.execute("true") end)
          weave.log(tostring(ok3))
          local ok4 = pcall(function() package.loadlib("x","y") end)
          weave.log(tostring(ok4))
          local ok5 = pcall(function() return string.dump(print) end)
          weave.log("dump", tostring(ok5))''')
        out = r.logs(5)
        self.assertTrue(out[0].startswith("false"))
        self.assertIn("os.lua", out[0])
        self.assertEqual(out[1:4], ["false", "false", "false"])

    def test_print_goes_to_trace_not_protocol(self):
        r = self.rt('print("hello", 1, true)')
        self.assertEqual(r.logs(1), ["hello 1 true"])

    def test_bytecode_is_not_loadable_as_main(self):
        r = self.rt("\x1bLua", init=False)
        r.send({"op": "init", "app": "t", "needs": {}, "metrics": r.metrics})
        m = r.recv_until("error")
        self.assertEqual(m["where"], b"load")

    def test_infinite_loop_is_cut_off_and_runtime_survives(self):
        r = self.rt('''local weave = require "weave"
          local screens = weave.need("s")
          screens:on("value", function() while true do end end)
          weave.log("ready")''', init={"needs": {"s": {"count": "one", "optional": False,
                                                        "caps": [cap(1, "sense.temperature", data=["value"])]}}}, budget=0.3)
        self.assertEqual(r.logs(1), ["ready"])
        r.send({"op": "data", "handle": 1, "name": "value", "value": 1.0})
        m = r.recv_until("error", 5)
        self.assertIn("沒有讓出", m["msg"].decode())
        r.send({"op": "data", "handle": 1, "name": "value", "value": 2.0})
        self.assertIn("沒有讓出", r.recv_until("error", 5)["msg"].decode())      # 還活著

    def test_memory_bomb_is_an_error_not_a_crash(self):
        r = self.rt('''local weave = require "weave"
          local ok, e = pcall(function() local t = {} for i = 1, 1e9 do t[i] = string.rep("x", 1000000) end end)
          weave.log(tostring(ok), tostring(e))''')
        out = r.logs(1, 15)[0]
        self.assertTrue(out.startswith("false"))
        self.assertIn("memory", out)

    def test_lua_error_is_reported_and_others_continue(self):
        r = self.rt('''local weave = require "weave"
          local t = weave.need("t")
          t:on("value", function(v) if v == 1 then error("boom") end weave.log("got", v) end)''',
                    init={"needs": {"t": {"count": "one", "optional": False,
                                          "caps": [cap(1, "sense.temperature", data=["value"])]}}})
        r.recv_until("subscribe")
        r.send({"op": "data", "handle": 1, "name": "value", "value": 1})
        err = r.recv_until("error")
        self.assertIn("boom", err["msg"].decode())
        r.send({"op": "data", "handle": 1, "name": "value", "value": 2})
        self.assertEqual(r.logs(1), ["got 2"])

    def test_syntax_error_in_main(self):
        r = self.rt("local x = = 1")
        m = r.recv_until("error")
        self.assertEqual(m["where"], b"load")



class RequireTests(RuntimeCase):
    """app 內的 require：點分名稱對應 app 目錄裡的 <a/b>.lua，同一個沙箱環境，每個 app 載入一次。"""

    def test_module_loads_once_and_shares_the_sandbox(self):
        r = self.rt('''local weave = require "weave"
          local a = require "ui.keys"
          local b = require "ui.keys"
          local c = require "helper"
          weave.log("same", tostring(a == b), a.hello(), tostring(c), tostring(require "weave" == weave))
          weave.log("loads", tostring(LOADS))''', files={
            "ui/keys.lua": '''LOADS = (LOADS or 0) + 1
              local weave = require "weave"
              local M = {}
              function M.hello() return "hi" end
              return M''',
            "helper.lua": "SEEN = 1",       # 不回傳值＝快取 true
        })
        out = r.logs(2)
        self.assertEqual(out[0], "same true hi true true")
        self.assertEqual(out[1], "loads 1")

    def test_module_can_require_siblings_cycles_and_failures_are_errors(self):
        r = self.rt('''local weave = require "weave"
          weave.log(require("a.b").name)
          local ok, err = pcall(require, "cyc1")
          weave.log(tostring(ok), tostring(err):match("循環") or tostring(err))
          local ok2 = pcall(require, "bad")
          local ok3, err3 = pcall(require, "bad")
          weave.log(tostring(ok2), tostring(ok3), tostring(err3):match("boom") or tostring(err3))
          local ok4, err4 = pcall(require, "syntax")
          weave.log(tostring(ok4), tostring(err4):match("syntax.lua") or tostring(err4))''', files={
            "a/b.lua": "return { name = require('a.c').name .. '!' }",
            "a/c.lua": "return { name = 'c' }",
            "cyc1.lua": "return require('cyc2')",
            "cyc2.lua": "return require('cyc1')",
            "bad.lua": "error('boom')",
            "syntax.lua": "this is not lua",
        })
        out = r.logs(4)
        self.assertEqual(out[0], "c!")
        self.assertEqual(out[1], "false 循環")
        self.assertEqual(out[2], "false false boom")          # 失敗不留半成品：再 require 會重跑，不是回「循環」
        self.assertEqual(out[3], "false syntax.lua")

    def test_names_that_leave_the_app_dir_are_errors(self):
        def setup(app_dir, outer):
            (outer / "outside.lua").write_text("return 'secret'", encoding="utf-8")
            (app_dir / "link.lua").symlink_to(outer / "outside.lua")            # 符號連結的檔案指到 app 目錄外
            (app_dir / "dirlink").symlink_to(outer, target_is_directory=True)   # 符號連結的目錄指到 app 目錄外
            (app_dir / "inlink.lua").symlink_to(app_dir / "ok.lua")             # 指回 app 目錄裡面的符號連結是允許的
        r = self.rt('''local weave = require "weave"
          local bad = {"..", "..outside", "a..b", ".a", "a.", "/etc/passwd", "../outside", "a/b", "a\\\\b", "", "os", "io",
                       "debug", "package", "ok.lua", "nope", "link", "dirlink.outside", "x y", "%2e%2e"}
          for _, n in ipairs(bad) do
            local ok, err = pcall(require, n)
            weave.log("bad", n, tostring(ok))
          end
          weave.log("link", tostring(require "inlink"))''', files={"ok.lua": "return 'ok'"}, setup=setup)
        out = r.logs(21)
        for line in out[:20]:
            self.assertTrue(line.startswith("bad ") and line.endswith(" false"), line)
        self.assertEqual(out[20], "link ok")

    def test_module_code_has_the_same_sandbox_as_main(self):
        r = self.rt('''local weave = require "weave"
          local seen = require "probe"
          weave.log(table.concat(seen, ","))''', files={"probe.lua": '''
            local out = {}
            for _, n in ipairs({"io", "os", "debug", "package", "load", "loadfile", "dofile", "collectgarbage", "utf8"}) do
              out[#out + 1] = n .. "=" .. type(_G[n])
            end
            out[#out + 1] = "string=" .. type(string)
            out[#out + 1] = "weave=" .. type(require "weave")
            local ok = pcall(function() return io.open("/etc/passwd") end)
            out[#out + 1] = "io.open=" .. tostring(ok)
            return out'''})
        got = r.logs(1)[0].split(",")
        self.assertEqual(got, ["io=nil", "os=nil", "debug=nil", "package=nil", "load=nil", "loadfile=nil", "dofile=nil",
                               "collectgarbage=nil", "utf8=nil", "string=table", "weave=table", "io.open=false"])

    def test_module_cannot_be_bytecode(self):
        r = self.rt('''local weave = require "weave"
          local ok, err = pcall(require, "bc")
          weave.log(tostring(ok))''', files={"bc.lua": "\x1bLua"})
        self.assertEqual(r.logs(1), ["false"])

    def test_require_resolves_from_the_app_dir_not_the_cwd(self):
        r = self.rt('''local weave = require "weave"
          weave.log(require("m").x)''', files={"m.lua": "return {x = 'here'}"})
        self.assertEqual(r.logs(1), ["here"])


class ApiTests(RuntimeCase):
    def test_need_shapes(self):
        needs = {
            "one": {"count": "one", "optional": False, "caps": [cap(1, "sense.temperature", node="a", cid="t", data=["value"])]},
            "all": {"count": "all", "optional": False, "caps": [cap(2, "input.button", cid="b1"), cap(3, "input.button", cid="b2")]},
            "none": {"count": "one", "optional": True, "caps": []},
            "none_all": {"count": "all", "optional": True, "caps": []},
        }
        r = self.rt('''local weave = require "weave"
          local one, all, none, none_all = weave.need("one"), weave.need("all"), weave.need("none"), weave.need("none_all")
          weave.log("one", one.node, one.kind, one.id, type(one.spec), #all, all[2].id, tostring(none), tostring(none_all))
          local ok, err = pcall(weave.need, "ghost")
          weave.log(tostring(ok), (tostring(err):gsub("^.-: ", "")))''', init={"needs": needs})
        out = r.logs(2)
        self.assertEqual(out[0], "one a sense.temperature t table 2 b2 nil nil")
        self.assertTrue(out[1].startswith("false"))
        self.assertIn("ghost", out[1])

    def test_store_get_set_roundtrip_notifies_the_hub_and_starts_from_the_init_store(self):
        r = self.rt('''local weave = require "weave"
          weave.log("init", tostring(weave.store.get("a")), tostring(weave.store.get("t").x))
          weave.store.set("a", 7)
          weave.store.set("t", { x = "y", list = { 1, 2 } })
          local t = weave.store.get("t")
          t.x = "改了複本"
          weave.log("now", weave.store.get("a"), weave.store.get("t").x, #weave.store.get("t").list)
          weave.store.set("a", nil)
          weave.log("del", tostring(weave.store.get("a")))''', init={"store": {"a": 1, "t": {"x": "舊"}}})
        self.assertEqual(r.logs(1), ["init 1 舊"])
        m = r.recv_until("store_set")
        self.assertEqual((m["key"], m["value"]), (b"a", 7))
        m = r.recv_until("store_set")
        self.assertEqual(m["key"], b"t")
        self.assertEqual(r.logs(1), ["now 7 y 2"])                  # 改複本不影響存的值
        m = r.recv_until("store_set")
        self.assertEqual((m["key"], m.get("value")), (b"a", None))
        self.assertEqual(r.logs(1), ["del nil"])

    def test_store_rejects_bad_keys_and_values(self):
        r = self.rt('''local weave = require "weave"
          local function try(k, v) local ok, e = pcall(weave.store.set, k, v) weave.log(tostring(ok)) end
          try("", 1) try("a b", 1) try(string.rep("k", 65), 1) try(5, 1)
          try("f", function() end) try("n", 0/0) try("c", (function() local t = {} t.t = t return t end)())
          try("ok_key-1.x:y", 1)''')
        self.assertEqual(r.logs(8), ["false"] * 7 + ["true"])

    def test_call_arguments_replies_and_defaults(self):
        needs = {"s": {"count": "one", "optional": False, "caps": [
            cap(1, "display.scene", methods={"show": ["scene"], "snapshot": []})]}}
        r = self.rt('''local weave = require "weave"
          local s = weave.need("s")
          local a = s:show({ background = "white", elements = { { kind = "rect", x = 1, y = 2, w = 3.0, h = 4, color = "black", filled = true } } })
          weave.log("a", tostring(a.ok), tostring(a.error))
          local b = s:snapshot()
          weave.log("b", tostring(b.ok), b.width, #b.pixels)
          local c = s:show({ background = "white", elements = {} })
          weave.log("c", tostring(c.ok), tostring(c.error), tostring(c.rpc_error))
          local ok, e = pcall(s.show, s, 1, 2)
          weave.log("d", tostring(ok))''', init={"needs": needs})
        m = r.recv_until("call")
        self.assertEqual((m["handle"], m["method"]), (1, b"show"))
        self.assertEqual(m["args"]["scene"]["background"], b"white")
        el = m["args"]["scene"]["elements"][0]
        self.assertEqual(el["w"], 3.0)
        self.assertIsInstance(el["w"], float)
        self.assertEqual(el["x"], 1)
        self.assertIs(el["filled"], True)
        r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"ok": True}})
        self.assertEqual(r.logs(1), ["a true nil"])
        m = r.recv_until("call")
        self.assertEqual((m["method"], m["args"]), (b"snapshot", {}))
        r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"width": 7, "pixels": b"\x00\x01"}})
        self.assertEqual(r.logs(1), ["b true 7 2"])         # 沒有 ok 欄位的結果會補 ok=true
        m = r.recv_until("call")
        self.assertEqual(m["args"]["scene"]["elements"], {})      # 空 table 編成 map，由 Hub 依契約轉 list
        r.send({"op": "reply", "id": m["id"], "ok": False, "error": "offline: x"})
        self.assertEqual(r.logs(2), ["c false offline: x true", "d false"])

    def test_sleep_and_concurrency(self):
        r = self.rt('''local weave = require "weave"
          local t = weave.need("t")
          t:on("value", function(v)
            weave.log("start", v)
            weave.sleep(0.2)
            weave.log("end", v)
          end)''', init={"needs": {"t": {"count": "one", "optional": False,
                                         "caps": [cap(1, "sense.temperature", data=["value"])]}}})
        r.recv_until("subscribe")
        t0 = time.monotonic()
        r.send({"op": "data", "handle": 1, "name": "value", "value": 1})
        r.send({"op": "data", "handle": 1, "name": "value", "value": 2})
        out = r.logs(4)
        self.assertEqual(out[:2], ["start 1", "start 2"])        # 第一個在睡的時候第二個照常開始
        self.assertEqual(sorted(out[2:]), ["end 1", "end 2"])
        self.assertGreaterEqual(time.monotonic() - t0, 0.19)

    def test_every(self):
        r = self.rt('''local weave = require "weave"
          local n = 0
          weave.every(0.05, function() n = n + 1 weave.log("tick", n) end)''')
        t0 = time.monotonic()
        out = r.logs(4)
        self.assertEqual(out, ["tick 1", "tick 2", "tick 3", "tick 4"])
        self.assertGreaterEqual(time.monotonic() - t0, 0.19)

    def test_lost_marks_offline(self):
        needs = {"s": {"count": "one", "optional": False, "caps": [cap(1, "display.scene", methods={"show": ["scene"]})]}}
        r = self.rt('''local weave = require "weave"
          local s = weave.need("s")
          weave.sleep(0.2)
          local res = s:show({ background = "white", elements = {} })
          weave.log(tostring(s.online), tostring(res.ok), tostring(res.error))''', init={"needs": needs})
        r.send({"op": "lost", "handle": 1})
        out = r.logs(1)[0]
        self.assertTrue(out.startswith("false false offline"))

    def test_quit_and_eof_exit_cleanly(self):
        r = self.rt("")
        r.send({"op": "quit"})
        self.assertEqual(r.p.wait(3), 0)
        r2 = self.rt("")
        r2.p.stdin.close()
        self.assertEqual(r2.p.wait(3), 0)

    def test_garbage_input_is_reported_not_fatal(self):
        r = self.rt("")
        r.p.stdin.write(b"zz\n0102\nff\n")
        r.p.stdin.flush()
        for _ in range(3):
            self.assertEqual(r.recv_until("error")["where"], b"runtime")
        r.send({"op": "quit"})
        self.assertEqual(r.p.wait(3), 0)

    def test_cbor_round_trip_through_lua(self):
        r = self.rt('''local weave = require "weave"
          local t = weave.need("t")
          t:on("value", function(v)
            weave.log("type", type(v), v.i, v.f, v.s, v.b, tostring(v.n), #v.a, v.a[3], v.m.k)
          end)''', init={"needs": {"t": {"count": "one", "optional": False,
                                         "caps": [cap(1, "sense.temperature", data=["value"])]}}})
        r.recv_until("subscribe")
        r.send({"op": "data", "handle": 1, "name": "value",
                "value": {"i": -5, "f": 1.5, "s": "中", "b": True, "n": None, "a": [1, 2, 3], "m": {"k": "v"}}})
        self.assertEqual(r.logs(1), ["type table -5 1.5 中 true nil 3 3 v"])


class LayoutTests(RuntimeCase):
    """layout 對各種螢幕規格排出的場景，一律要通過 C 的 validate（或被拒絕時有明確原因）。"""

    def scenes(self, specs, opts_list):
        needs = {"s": {"count": "all", "optional": False,
                       "caps": [cap(i + 1, "display.scene", spec=sp, methods={"show": ["scene"]}) for i, sp in enumerate(specs)]}}
        script = '''local weave = require "weave"
          local screens = weave.need("s")
          local OPTS = %s
          for _, o in ipairs(OPTS) do
            for _, s in ipairs(screens) do
              s:show(weave.layout.big_number(s.spec, o))
            end
          end'''
        # 把 opts 用 Lua 字面值寫進去
        def lua(v):
            if isinstance(v, dict):
                return "{" + ",".join("%s=%s" % (k, lua(x)) for k, x in v.items()) + "}"
            if isinstance(v, list):
                return "{" + ",".join(lua(x) for x in v) + "}"
            if isinstance(v, bytes):
                return '"' + "".join("\\%d" % b for b in v) + '"'
            if isinstance(v, str):
                return '"%s"' % v
            return repr(v)
        r = self.rt(script % lua(opts_list), init={"needs": needs})
        out = []
        for _ in range(len(specs) * len(opts_list)):
            m = r.recv_until("call")
            r.send({"op": "reply", "id": m["id"], "ok": True, "result": {"ok": True}})
            out.append((specs[m["handle"] - 1], m["args"]["scene"]))
        return out

    def check(self, spec, raw_scene):
        ck = contract.checker(lenient=True)
        scene = ck.check("Scene", raw_scene)
        return scene_lib().validate(spec, scene), scene

    def test_valid_on_many_screen_shapes(self):
        specs = []
        for w, h, pal in itertools.product((128, 200, 240, 320), (64, 200, 284), (["white", "black"], ["white", "black", "red", "yellow"],
                                                                                    ["white", "black", "red", "yellow", "green", "blue", "gray"])):
            specs.append(dict(SPEC_E, width=w, height=h, palette=pal, max_mask_bytes=(w + 7) // 8 * h))
        opts = [{"title": "Indoor", "value": 23.5, "unit": "C", "footer": "1/2"},
                {"title": "Humidity", "value": 100.0, "unit": "%RH", "footer": "2/2"},
                {"title": "Temp", "value": -10.5, "unit": "C"},
                {"value": 5.0}]
        bad = []
        for spec, raw in self.scenes(specs, opts):
            res, scene = self.check(spec, raw)
            if not res.ok:
                bad.append((spec["width"], spec["height"], len(spec["palette"]), res.message))
        # 64 高、128 寬的小螢幕放不下「標題＋大數字＋頁尾」時，由 validator 明確拒絕；其餘必須通過
        for w, h, n, msg in bad:
            self.assertLessEqual(h, 64, (w, h, n, msg))
        self.assertLess(len(bad), 30)

    def test_accent_color_rule(self):
        e = dict(SPEC_E)
        c6 = dict(SPEC_E, width=240, height=284, palette=["white", "black", "red", "yellow", "green", "blue", "gray"])
        mono = dict(SPEC_E, palette=["white", "black"])
        got = self.scenes([e, c6, mono], [{"title": "T", "value": 1.0, "unit": "C"}])
        accents = []
        for spec, raw in got:
            res, scene = self.check(spec, raw)
            self.assertTrue(res.ok, res.message)
            big = [el for el in scene["elements"] if el["kind"] == "text" and el["tier"] == "large"][0]
            accents.append(big["color"])
        self.assertEqual(accents, ["red", "blue", "black"])

    def test_title_mask_centered_and_falls_back_when_too_big(self):
        mask = {"w": 40, "h": 20, "bits": bytes(5 * 20)}
        spec = dict(SPEC_E)
        (s1, raw1), (s2, raw2) = self.scenes([spec, dict(spec, max_mask_bytes=10)],
                                             [{"title": "Indoor", "title_mask": mask, "value": 1.0, "unit": "C"}])
        res, sc = self.check(s1, raw1)
        self.assertTrue(res.ok, res.message)
        m = [e for e in sc["elements"] if e["kind"] == "mask"][0]
        self.assertEqual(m["x"], (200 - 40) // 2)
        res, sc = self.check(s2, raw2)
        self.assertTrue(res.ok, res.message)
        self.assertEqual([e for e in sc["elements"] if e["kind"] == "mask"], [])
        self.assertTrue([e for e in sc["elements"] if e["kind"] == "text" and e["text"] == "Indoor"])

    def test_oversized_text_is_left_to_the_validator(self):
        spec = dict(SPEC_E, width=40, height=40)
        ((s, raw),) = self.scenes([spec], [{"title": "A very long title", "value": 123456.7, "unit": "C"}])
        res, _ = self.check(s, raw)
        self.assertFalse(res.ok)
        self.assertIn(res.code, ("out_of_bounds", "unknown_tier"))


if __name__ == "__main__":
    unittest.main()
