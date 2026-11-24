"""weave_rt 拆成可攜核心（runtime/rt_core.c）＋ Linux 平台（rt_linux.c）＋ ESP-IDF 平台（firmware/idf/common/ew_runtime）之後的守衛。

- Linux 的 weave-rt 行為完全不變：三個情境的輸出和拆分前錄下的對照逐行相同。
- 新的上限（指令數、記憶體）：app 失控時這一輪被中止、runtime 還活著。
- 核心不碰任何平台（沒有檔案系統、stdin、poll、realpath、ESP-IDF），所有狀態在 rt 結構裡。
- 只有一份 weave.lua：韌體直接從 runtime/lua/ 嵌入。
"""
import re
import subprocess
import sys
import unittest
from pathlib import Path

from tests.support import ROOT, build
from tests.test_runtime import RT, RuntimeCase, cap

sys.path.insert(0, str(ROOT / "tests" / "data" / "rt_golden"))
import scenarios  # noqa: E402

CORE = ROOT / "runtime" / "rt_core.c"
GOLDEN = ROOT / "tests" / "data" / "rt_golden"
SENSOR = {"t": {"count": "one", "optional": False, "caps": [cap(1, "sense.temperature", data=["value"])]}}


def code(path):
    t = Path(path).read_text(encoding="utf-8")
    t = re.sub(r"/\*.*?\*/", "", t, flags=re.S)
    return "\n".join(l.split("//")[0] for l in t.splitlines())


class LinuxBehaviourUnchanged(unittest.TestCase):
    def test_linux_output_identical_to_golden(self):
        binary = build("build/weave-rt")
        for name in scenarios.NAMES:
            with self.subTest(name):
                want = scenarios.decode((GOLDEN / (name + ".out")).read_bytes())
                got = scenarios.decode(scenarios.run(name, binary))
                self.assertEqual(got, want)


class Limits(RuntimeCase):
    def errors_until(self, r, needle, timeout=8.0):
        seen = []
        for _ in range(8):
            m = r.recv_until("error", timeout)
            seen.append(m["msg"].decode())
            if needle in seen[-1]:
                return seen
        self.fail("沒有收到含「%s」的 error：%r" % (needle, seen))

    def test_instr_limit_stops_loop_and_runtime_survives(self):
        r = self.rt('''local weave = require "weave"
          local t = weave.need("t")
          t:on("value", function(v) if v == 1 then while true do end end weave.log("alive", v) end)''',
                    init={"needs": SENSOR}, args=("--instr-limit", "1000000"))
        r.recv_until("subscribe")
        r.send({"op": "data", "handle": 1, "name": "value", "value": 1})
        self.errors_until(r, "指令")
        r.send({"op": "data", "handle": 1, "name": "value", "value": 2})
        self.assertEqual(r.logs(1), ["alive 2"])          # 之後還能處理下一則
        r.send({"op": "quit"})
        self.assertEqual(r.p.wait(5), 0)

    def test_instr_limit_is_per_turn_not_cumulative(self):
        r = self.rt('''local weave = require "weave"
          local t = weave.need("t")
          t:on("value", function(v) for i = 1, 300000 do end weave.log("done", v) end)''',
                    init={"needs": SENSOR}, args=("--instr-limit", "1000000"))
        r.recv_until("subscribe")
        for v in range(1, 6):                              # 每一則都用掉約 60 萬條指令；累計超過上限也不能被中止
            r.send({"op": "data", "handle": 1, "name": "value", "value": v})
        self.assertEqual(r.logs(5), ["done %d" % v for v in range(1, 6)])

    def test_mem_limit_stops_bomb(self):
        r = self.rt('''local weave = require "weave"
          local t = weave.need("t")
          local keep = {}
          t:on("value", function(v)
            if v == 1 then for i = 1, 1e9 do keep[#keep + 1] = string.rep("x", 1000) .. i end end
            keep = {}
            weave.log("alive", v)
          end)''', init={"needs": SENSOR}, args=("--mem-limit", "1048576"))
        r.recv_until("subscribe")
        r.send({"op": "data", "handle": 1, "name": "value", "value": 1})
        self.errors_until(r, "記憶體")
        r.send({"op": "data", "handle": 1, "name": "value", "value": 2})
        self.assertEqual(r.logs(1), ["alive 2"])
        self.assertIsNone(r.p.poll())                      # 沒有 segfault

    def test_mem_limit_bomb_in_main_chunk_leaves_a_live_runtime(self):
        # 裝置自我測試用的情境：炸彈在 main 本體（不是回呼），上限很小；之後送進來的訊息還要處理得了
        r = self.rt('''local weave = require "weave"
          local keep = {}
          for i = 1, 1e9 do keep[#keep + 1] = string.rep("x", 1000) .. i end''', init=False, args=("--mem-limit", "393216"))      # 384 KB: the built-in Lua files (weave, layout, ui) take about 300 KB of the state
        r.send({"op": "init", "app": "t", "needs": {}, "metrics": r.metrics})
        self.errors_until(r, "記憶體")
        r.send({"op": "data", "handle": 1, "name": "go", "value": 2})
        r.send({"op": "quit"})
        self.assertEqual(r.p.wait(5), 0)

    def test_defaults_are_unchanged_without_options(self):
        r = self.rt('''local weave = require "weave"
          local n = 0
          for i = 1, 3000000 do n = n + i end
          weave.log("sum", n)''')
        self.assertEqual(r.logs(1), ["sum 4500001500000"])      # 預設不限指令數

    def test_stats_are_reported_on_stderr(self):
        r = self.rt('''local weave = require "weave"
          local t = weave.need("t")
          t:on("value", function(v) if v == 1 then while true do end end end)''',
                    init={"needs": SENSOR}, args=("--instr-limit", "500000", "--print-stats"))
        r.recv_until("subscribe")
        r.send({"op": "data", "handle": 1, "name": "value", "value": 1})
        r.recv_until("error", 8)
        r.send({"op": "quit"})
        r.p.wait(5)
        err = r.p.stderr.read().decode()
        m = re.search(r"mem_peak=(\d+) instr_max_turn=(\d+) limit_hits=(\d+)", err)
        self.assertIsNotNone(m, err)
        self.assertGreater(int(m.group(1)), 10000)
        self.assertGreaterEqual(int(m.group(2)), 500000)
        self.assertGreaterEqual(int(m.group(3)), 1)


class CoreIsPortable(unittest.TestCase):
    def test_core_is_portable(self):
        c = code(CORE)
        for pat in (r"#\s*include\s*<stdio\.h>", r"#\s*include\s*<poll\.h>", r"#\s*include\s*<unistd\.h>", r"\brealpath\b",
                    r"\bfopen\b", r"\besp_\w+", r"\bfreertos\b", r"#\s*include\s*<sys/", r"#\s*include\s*<time\.h>",
                    r"\bclock_gettime\b", r"\bmalloc\b", r"\brealloc\b", r"\bfree\s*\("):
            self.assertIsNone(re.search(pat, c), "rt_core.c 不能出現 %s" % pat)

    def test_core_has_no_mutable_file_statics(self):
        c = code(CORE)
        bad = re.findall(r"(?m)^\s*static\s+(?!const\b)(?![^;{(]*\()[^;{]*[;=]", c)
        bad += re.findall(r"(?m)^(?!static|typedef|#|\s|\})[A-Za-z_][\w \*]*\s+\w+(?:\[[^\]]*\])?\s*(?:=[^;]*)?;", c)   # 沒有 static 的全域變數
        self.assertEqual([b for b in bad if "extern" not in b], [], "rt_core.c 不能有檔案層級的可變變數（可以同時有多個 rt）")

    def test_two_instances_are_possible_in_one_process(self):
        # 守衛的另一面：rt_new 回新結構，不是單例
        h = (ROOT / "runtime" / "rt_core.h").read_text(encoding="utf-8")
        self.assertRegex(h, r"rt \*rt_new\(const rt_platform \*\w+, const rt_limits \*\w+, int virtual_clock\);")
        for fn in ("rt_deliver", "rt_tick", "rt_timeout_ms", "rt_quit_requested", "rt_request_abort", "rt_stats_get", "rt_free"):
            self.assertIn(fn, h)

    def test_old_weave_rt_is_gone_and_makefile_builds_the_split(self):
        self.assertFalse((ROOT / "runtime" / "weave_rt.c").exists(), "取代就刪舊：weave_rt.c 要刪")
        mk = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("runtime/rt_core.c", mk)
        self.assertIn("runtime/rt_linux.c", mk)
        self.assertNotIn("weave_rt.c", mk)

    def test_linux_platform_owns_the_io(self):
        c = code(ROOT / "runtime" / "rt_linux.c")
        for needle in ("poll(", "realpath(", "int main("):
            self.assertIn(needle, c)


class OnlyOneWeaveLua(unittest.TestCase):
    def test_only_one_weave_lua(self):
        found = []
        for p in ROOT.rglob("weave.lua"):
            rel = p.relative_to(ROOT)
            if rel.parts[0] in ("build", "deps", "out", ".git"):
                continue
            found.append(str(rel))
        self.assertEqual(found, ["runtime/lua/weave.lua"])

    def test_firmware_embeds_runtime_lua_by_path_not_by_copy(self):
        t = (ROOT / "firmware" / "idf" / "common" / "ew_runtime" / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("runtime/lua", t)
        self.assertIn("runtime/embed.py", t)
        self.assertIn("runtime/rt_core.c", t)
        self.assertIn("runtime/wcbor.c", t)
        self.assertIn("deps/lua/src", t)
        self.assertNotRegex(t, r"\.lua\s*\n.*COPY|file\(COPY")

    def test_core_loads_exactly_the_files_in_runtime_lua(self):
        names = sorted(p.stem for p in (ROOT / "runtime" / "lua").glob("*.lua"))
        c = CORE.read_text(encoding="utf-8")
        used = sorted(set(re.findall(r"rt_(\w+)_bc\b", c)))
        self.assertEqual(used, names)


class BuiltinLibrariesLoadOnFirstUse(unittest.TestCase):
    """weave.layout、weave.forecast、weave.ui 與整頁版面（layout_panels、layout_photo_half）第一次用到才載入，而且載的是去掉除錯資訊的位元碼：
    每個 app 一個 Lua state，用不到的函式庫不該佔它的記憶體上限。量的是 sys-host 的 Lua 記憶體（mem_used）。"""

    def used(self, app):
        from tests.support_sys import SysHost
        h = SysHost()
        try:
            h.cmd("start")
            h.cmd("launch " + app)
            return h.info()["mem_used"]
        finally:
            h.close()

    def test_an_app_that_needs_no_library_does_not_pay_for_them(self):
        hello, with_ui = self.used("t_hello"), self.used("t_ui")
        self.assertLess(hello, 100_000)                       # 只有 weave.lua（舊版：全部函式庫都載，約 322,000）
        self.assertLess(with_ui, 200_000)                     # 用 weave.ui 的 app：layout、整頁版面、forecast 都沒載（weave.ui 只要 weave.nav；舊版約 380,000）
        self.assertGreater(with_ui, hello + 50_000)           # 而且 ui 真的有載進來（不是量到同一個東西）

    def test_the_libraries_are_binary_chunks_without_debug_info(self):
        src = (ROOT / "build" / "rt_embed.c").read_text(encoding="utf-8")
        for name in ("weave", "layout", "layout_panels", "layout_photo_half", "forecast", "ui"):
            m = re.search(r"rt_%s_bc\[\] = \{(\d+),(\d+),(\d+),(\d+)" % name, src)
            self.assertEqual(tuple(int(x) for x in m.groups()), (0x1b, 0x4c, 0x75, 0x61), name)    # "\x1bLua"：位元碼，不是原始碼

    def test_the_embedded_sources_are_not_in_the_image(self):
        core = CORE.read_text(encoding="utf-8")
        self.assertNotIn('"t"', core[core.index("static int run_embedded"):core.index("static void set_init_error")])


class FirmwareSelfTest(unittest.TestCase):
    def test_selftest_is_wired_in_and_cannot_stop_the_boot(self):
        k = (ROOT / "firmware" / "idf" / "metalio" / "main" / "Kconfig.projbuild").read_text(encoding="utf-8")
        self.assertRegex(k, r"config EW_RT_SELFTEST\s+bool[^\n]*\n\s+default n")        # 校正做完了，每次開機多花約 2 秒：預設關，要的時候 --sdk-opt 打開
        s = (ROOT / "firmware" / "idf" / "metalio" / "main" / "rt_selftest.c").read_text(encoding="utf-8")
        for needle in ("rt selftest ok", "instr_per_s=", "heap_peak=", "loop_stopped=", "bomb_stopped=", "internal_free="):
            self.assertIn(needle, s)
        app = (ROOT / "firmware" / "idf" / "metalio" / "main" / "app_main.cpp").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"rt_selftest_run\(", app)), 1, "app_main.cpp 只加一行呼叫")


if __name__ == "__main__":
    unittest.main()
