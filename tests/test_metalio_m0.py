"""Metalio M0 排版試驗（計畫 Task 3；docs/metalio-m0-bench.md）：試驗程式與字型工具在主機上能驗的部分。

裝置上的時間與記憶體要主控者上機量；這裡驗：原文固定 600 字且是唯一來源、字型工具的字集（含原文每個字、3,000 字、依碼點排序）、
斷行排版（每個字都有點陣、不超出頁面、標點不出現在行首、整頁交給場景渲染器畫得出來）、試驗預設關而且不進預設映像、板子層有分項計時可讀。
"""
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT

DOC = ROOT / "docs" / "metalio-m0-bench.md"
TOOL = ROOT / "tools" / "ewfont.py"
MAIN = ROOT / "firmware" / "idf" / "metalio" / "main"
TEXT_RE = re.compile(r"<!-- m0-text:start -->\n(.*?)\n<!-- m0-text:end -->", re.S)
NO_START = set("，。、；：！？」』）》〉…—,.;:!?)")


def load_tool():
    spec = importlib.util.spec_from_file_location("ewfont", TOOL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ewfont"] = mod
    spec.loader.exec_module(mod)
    return mod


def doc_text():
    m = TEXT_RE.search(DOC.read_text(encoding="utf-8"))
    return m.group(1)


def can_render():
    try:
        tool = load_tool()
        tool.find_bold_font()
        return True
    except Exception:
        return False


class SourceText(unittest.TestCase):
    def test_the_page_text_is_exactly_600_characters_and_appears_once(self):
        t = DOC.read_text(encoding="utf-8")
        self.assertEqual(len(TEXT_RE.findall(t)), 1)
        text = doc_text()
        self.assertEqual(len(text.replace("\n", "")), 600)                     # 含標點、不含換行
        self.assertGreaterEqual(text.count("\n"), 2)                           # 至少三段：有段落換行可排
        self.assertNotIn("\r", text)

    def test_the_doc_states_the_font_license_the_command_lines_and_the_real_device_results(self):
        t = DOC.read_text(encoding="utf-8")
        for needle in ("Noto Sans CJK TC", "SIL Open Font License", "tools/ewfont.py", "--sdk-opt CONFIG_EW_M0_BENCH=y", "EW_M0_BENCH",
                       "300 ms", "60 KB", "不用 LVGL"):
            self.assertIn(needle, t, needle)
        res = t[t.index("## 結果"):t.index("## 結論")]
        self.assertIn("真機", res.splitlines()[0])                              # 結果標題標明是真機（2026-11-24 已量，commit 31950cd）
        self.assertEqual(re.findall(r"\|\s*\|\s*\|\s*\|?\s*$", res, re.M), [])   # 結果表不再有空格子


class FontCharset(unittest.TestCase):
    def test_charset_has_3000_sorted_chars_containing_every_char_of_the_text_ascii_and_punctuation(self):
        tool = load_tool()
        text = doc_text()
        cs = tool.charset_m0(3000)
        self.assertEqual(len(cs), 3000)
        self.assertEqual(len(set(cs)), 3000)
        self.assertEqual(cs, sorted(cs, key=ord))
        for c in text.replace("\n", ""):
            self.assertIn(c, cs, c)
        for c in map(chr, range(0x20, 0x7F)):
            self.assertIn(c, cs)
        for c in tool.FULLWIDTH_PUNCT:
            self.assertIn(c, cs)
        self.assertEqual(tool.charset_m0(3000), cs)                          # 決定性

    def test_the_big5_fill_is_the_first_level_set_in_code_order(self):
        tool = load_tool()
        b = tool.big5_level1()
        self.assertEqual(b[0], "一")                                            # 0xA440
        self.assertGreater(len(b), 5000)
        self.assertLessEqual(len(b), 5401)

    def test_too_many_required_characters_is_refused(self):
        tool = load_tool()
        with self.assertRaises(tool.FontError):
            tool.charset_m0(100)


@unittest.skipUnless(can_render() and shutil.which("gcc"), "需要 Pillow、Noto Sans CJK TC Bold 與 gcc")
class LayoutOnTheHost(unittest.TestCase):
    """用工具真的產生字型檔（EWF1）與原文 C 檔，和 m0_bench.c 的版面程式（M0_HOST）一起編成主機程式，再接場景渲染器畫出來。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="m0-test-"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        font = cls.tmp / "m0_font.ewf"
        text_c = cls.tmp / "m0_text.c"
        for args in (["build", "--px", "20", "--set", "m0", "--out", str(font)], ["m0-text", "--out", str(text_c)]):
            r = subprocess.run([sys.executable, str(TOOL)] + args, capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        harness = cls.tmp / "harness.c"
        harness.write_text(r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "m0_bench.h"
#include "weave_contract.h"

static weave_element els[M0_MAX_ELEMENTS];
static uint8_t fb[480 * 800];
static ew_font font;

static void dump(const char *tag, unsigned skip) {
    static const char *const pal[] = {"white", "black"};
    static const char *const tiers[] = {"small"};
    weave_spec spec = {480, 800, pal, 2, tiers, 1, M0_MAX_ELEMENTS, 48000, 0};
    m0_layout_stats st = m0_layout(&font, m0_text, skip, els, M0_MAX_ELEMENTS);
    weave_scene sc = {"white", els, st.elements};
    weave_status w = weave_render(&spec, &sc, fb, sizeof(fb));
    unsigned black = 0, i;
    for (i = 0; i < sizeof(fb); i++) black += fb[i] == 1;
    printf("%s chars=%u missing=%u lines=%u elements=%u hanging=%u truncated=%d right=%u bottom=%u render=%d black=%u\n", tag, st.chars, st.missing, st.lines,
           st.elements, st.hanging, st.truncated, st.max_right_px, st.bottom_px, (int)w.code, black);
    for (i = 0; i < st.elements; i++) {   /* 每個元素：找出是哪個字（比對點陣位址），印筆位置（元素位置減掉字的位移）與寬 */
        const uint8_t *s = (const uint8_t *)m0_text;
        size_t n = strlen(m0_text), off = 0;
        unsigned cp_found = 0;
        int px = 0, py = 0;
        while (off < n) {
            uint32_t cp = 0;
            ew_glyph g;
            unsigned used = m0_utf8_next(s + off, n - off, &cp);
            if (used == 0u) { off++; continue; }
            off += used;
            if (ew_font_find(&font, cp, &g) && g.bits == els[i].bits) { cp_found = cp; px = els[i].x - g.x_off; py = els[i].y - g.y_off; break; }
        }
        printf("E %s %d %d %u %d\n", tag, px, py, cp_found, (int)els[i].w);
    }
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    FILE *fp = fopen(argv[1], "rb");
    size_t n;
    uint8_t *buf;
    unsigned i;
    uint32_t cp = 0;
    ew_glyph g;
    fseek(fp, 0, SEEK_END); n = (size_t)ftell(fp); fseek(fp, 0, SEEK_SET);
    buf = malloc(n);
    if (fread(buf, 1, n, fp) != n || ew_font_open(&font, buf, n) != EW_FONT_OK) return 2;
    printf("glyphs=%u px=%u find_a=%d find_missing=%d\n", (unsigned)font.n, (unsigned)font.px, ew_font_find(&font, 'A', &g), !ew_font_find(&font, 0x1F600, &g));
    printf("utf8=%u,%u,%u,%u bad=%u nostart=%d,%d\n", m0_utf8_next((const uint8_t *)"A", 1, &cp), m0_utf8_next((const uint8_t *)"\xe9\x9b\xbb", 3, &cp),
           m0_utf8_next((const uint8_t *)"\xe9\x9b", 2, &cp), m0_utf8_next((const uint8_t *)"\xc3\x28", 2, &cp), m0_utf8_next((const uint8_t *)"\xff", 1, &cp),
           m0_no_line_start(0xFF0C), m0_no_line_start(0x96FB));
    (void)i;
    dump("p1", 0);
    dump("p2", 6);
    return 0;
}
''')
        exe = cls.tmp / "harness"
        build_dir = ROOT / "build" / "gen"
        if not (build_dir / "weave_contract.h").exists():
            subprocess.run(["make", "-s", "gen"], cwd=ROOT, check=True)
        r = subprocess.run(["gcc", "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-pedantic", "-DM0_HOST", "-I" + str(MAIN), "-I" + str(ROOT / "scene"), "-I" + str(build_dir),
                            "-I" + str(ROOT / "firmware" / "ew_font"), str(MAIN / "m0_bench.c"), str(text_c), str(harness), str(ROOT / "firmware" / "ew_font" / "ew_font.c"),
                            str(ROOT / "scene" / "weave_scene.c"), str(ROOT / "scene" / "font_data.c"), "-o", str(exe)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        out = subprocess.run([str(exe), str(font)], capture_output=True, text=True, check=True).stdout.splitlines()
        cls.out = out
        cls.pages = {}
        for tag in ("p1", "p2"):
            head = next(l for l in out if l.startswith(tag + " "))
            cls.pages[tag] = {"stats": dict(kv.split("=") for kv in head.split()[1:]),
                              "els": [tuple(int(x) for x in l.split()[2:]) for l in out if l.startswith("E " + tag + " ")]}

    def test_the_font_table_is_sorted_and_the_pure_helpers_behave(self):
        self.assertEqual(self.out[0], "glyphs=3000 px=20 find_a=1 find_missing=1")
        self.assertEqual(self.out[1], "utf8=1,3,0,0 bad=0 nostart=1,0")

    def test_every_character_is_placed_and_nothing_goes_missing_or_off_the_page(self):
        for tag, page in self.pages.items():
            s = page["stats"]
            with self.subTest(page=tag):
                self.assertEqual(s["chars"], "600")                            # 第二頁起點不同、字數相同
                self.assertEqual(s["missing"], "0")
                self.assertEqual(s["truncated"], "0")
                self.assertLessEqual(int(s["lines"]), 30)                      # 一頁放得下：(800-2*16)/25＝30 行
                self.assertLessEqual(int(s["right"]), 480)
                self.assertLessEqual(int(s["bottom"]), 800 - 16)
                self.assertEqual(int(s["elements"]), len(page["els"]))
                self.assertGreater(int(s["elements"]), 500)                    # 600 字幾乎每個字都有墨
                self.assertEqual(s["render"], "0")                             # 場景渲染器整份通過
                self.assertTrue(0.04 < int(s["black"]) / (480 * 800) < 0.35, s["black"])   # 畫面不是空白也不是一片黑

    def test_no_line_starts_with_punctuation_that_may_not_start_a_line(self):
        for tag, page in self.pages.items():
            lines = {}
            for x, y, cp, w in page["els"]:
                lines.setdefault(y, []).append((x, cp))
            self.assertGreaterEqual(len(lines), 20)
            for y, items in lines.items():
                first = min(items)[1]
                with self.subTest(page=tag, y=y):
                    self.assertNotIn(chr(first), NO_START)

    def test_hanging_punctuation_stays_inside_the_page(self):
        for page in self.pages.values():
            for x, y, cp, w in page["els"]:       # x、y 是筆位置（元素位置減掉字的外框位移）
                self.assertLessEqual(x + 20, 480)
                self.assertGreaterEqual(x, 20)

    def test_the_second_page_is_a_different_layout_of_the_same_text(self):
        a, b = self.pages["p1"]["els"], self.pages["p2"]["els"]
        self.assertNotEqual(a, b)
        self.assertEqual(sorted(c for _, _, c, _ in a), sorted(c for _, _, c, _ in b))   # 同一批字


class ExperimentStaysOutOfTheDefaultBuild(unittest.TestCase):
    def test_kconfig_is_off_by_default_and_the_sources_are_added_only_when_it_is_on(self):
        k = (MAIN / "Kconfig.projbuild").read_text(encoding="utf-8")
        m = re.search(r"config EW_M0_BENCH\n\s+bool[^\n]*\n\s+default n\b", k)
        self.assertIsNotNone(m)
        c = "\n".join(l for l in (MAIN / "CMakeLists.txt").read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
        gate = "if(NOT CMAKE_BUILD_EARLY_EXPANSION AND CONFIG_EW_M0_BENCH)"
        body = c[c.index(gate):c.index("idf_component_register")]
        self.assertIn('"m0_bench.c"', body)
        self.assertNotIn("m0_bench", c[:c.index(gate)])
        self.assertNotIn("m0_bench", c[c.index("idf_component_register"):])
        self.assertIn("m0_font.ewf", body)                  # 字型與原文由 tools/ewfont.py 在建置時產生、嵌進映像
        self.assertIn("m0-text", body)
        a = (MAIN / "app_main.cpp").read_text(encoding="utf-8")
        for use in ("m0_bench_run", "m0_present", 'include "m0_bench.h"'):
            self.assertTrue(re.search(r"#if CONFIG_EW_M0_BENCH(?:(?!#endif).)*%s" % re.escape(use), a, re.S), use)   # 每一處用到都在 #if 裡

    def test_the_generated_font_files_are_not_in_git(self):
        r = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True).stdout
        self.assertNotIn("m0_font.ewf", r)
        self.assertNotIn("m0_text.c", r)
        self.assertFalse((ROOT / "firmware" / "idf" / "metalio" / "main" / "m0_font.h").exists())

    def test_the_board_layer_reports_rotate_send_and_busy_times_for_the_bench(self):
        h = (ROOT / "firmware/idf/metalio/components/metalio_board/include/board_display.hpp").read_text(encoding="utf-8")
        self.assertIn("struct PresentStats", h)
        for f in ("rotate_ms", "send_ms", "busy_ms"):
            self.assertIn(f, h)
        c = (ROOT / "firmware/idf/metalio/components/metalio_board/board_display.cpp").read_text(encoding="utf-8")
        self.assertIn("g_stats.rotate_ms", c)
        self.assertIn("g_stats.busy_ms", c)


if __name__ == "__main__":
    unittest.main()
