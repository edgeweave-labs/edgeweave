"""離線中文（Metalio 第二波 Task 3）：firmware/ew_font（C，ctypes 載 build/libew_font.so）與 tools/ewfont.py 的測試。

字型檔格式 EWF1、斷行與 Hub 的 sim.raster.wrap_lines 同一組向量、缺字畫方框、緩衝不越界、壞檔不當機（ASan）、授權與設計文件。
"""
import ctypes
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT, build

sys.path.insert(0, str(ROOT / "tools"))
import ewfont  # noqa: E402
from sim import raster  # noqa: E402

LIB = ROOT / "build" / "libew_font.so"
VECTORS = ROOT / "tests" / "data" / "raster_wrap_vectors.json"


def can_render():
    try:
        ewfont.find_bold_font()
        return True
    except Exception:
        return False


class Font(ctypes.Structure):
    _fields_ = [("table", ctypes.c_void_p), ("bitmaps", ctypes.c_void_p), ("n", ctypes.c_uint32),
                ("px", ctypes.c_uint16), ("ascent", ctypes.c_uint16), ("descent", ctypes.c_uint16)]


class Glyph(ctypes.Structure):
    _fields_ = [("cp", ctypes.c_uint32), ("adv", ctypes.c_uint8), ("w", ctypes.c_uint8), ("h", ctypes.c_uint8),
                ("x_off", ctypes.c_int8), ("y_off", ctypes.c_int8), ("bits", ctypes.c_void_p)]


class Line(ctypes.Structure):
    _fields_ = [("start", ctypes.c_uint32), ("len", ctypes.c_uint32), ("width", ctypes.c_int)]


class Layout(ctypes.Structure):
    _fields_ = [("lines", ctypes.POINTER(Line)), ("cap", ctypes.c_uint), ("n", ctypes.c_uint), ("width", ctypes.c_int),
                ("height", ctypes.c_int), ("missing", ctypes.c_uint)]


class FontSet(ctypes.Structure):
    _fields_ = [("fonts", ctypes.POINTER(ctypes.POINTER(Font))), ("n", ctypes.c_uint)]


E_BAD, E_TOO_LARGE = -1, -2


def load_lib():
    build("build/libew_font.so")
    lib = ctypes.CDLL(str(LIB))
    lib.ew_font_open.argtypes = [ctypes.POINTER(Font), ctypes.c_char_p, ctypes.c_size_t]
    lib.ew_font_find.argtypes = [ctypes.POINTER(Font), ctypes.c_uint32, ctypes.POINTER(Glyph)]
    lib.ew_font_pick.argtypes = [ctypes.POINTER(FontSet), ctypes.c_int]
    lib.ew_font_pick.restype = ctypes.POINTER(Font)
    lib.ew_text_measure.argtypes = [ctypes.POINTER(Font), ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int, ctypes.POINTER(Layout)]
    lib.ew_text_render.argtypes = [ctypes.POINTER(Font), ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t,
                                   ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
    return lib


def open_font(lib, data):
    """回傳 (ew_font, 保住資料的 buffer)。"""
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    f = Font()
    rc = lib.ew_font_open(ctypes.byref(f), buf, len(data))
    return rc, f, buf


def synthetic_font(advance_of, chars, px=16, asc=13, desc=3):
    """沒有點陣、字距自訂的字型（測斷行用，不需要 Pillow）。"""
    return ewfont.pack_ewf(px, asc, desc, [(ord(c), advance_of(c), 0, 0, 0, 0, b"") for c in sorted(set(chars), key=ord)])


def measure(lib, f, text, max_width, cap=64):
    raw = text.encode("utf-8")
    lines = (Line * cap)()
    out = Layout(lines, cap, 0, 0, 0, 0)
    assert lib.ew_text_measure(ctypes.byref(f), raw, len(raw), max_width, ctypes.byref(out)) == 0
    return [raw[lines[i].start:lines[i].start + lines[i].len].decode("utf-8") for i in range(min(out.n, cap))], out


def render(lib, f, text, max_width, cap=4096, sentinel=0):
    raw = text.encode("utf-8")
    buf = (ctypes.c_uint8 * (cap + 8))(*([0] * cap + [sentinel] * 8))
    w, h, miss = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(-1)
    rc = lib.ew_text_render(ctypes.byref(f), raw, len(raw), max_width, buf, cap, ctypes.byref(w), ctypes.byref(h), ctypes.byref(miss))
    return rc, w.value, h.value, miss.value, bytes(buf)


class FormatAndOpen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = load_lib()
        cls.good = synthetic_font(lambda c: 16, "電子紙abc ")

    def test_open_accepts_a_good_file(self):
        rc, f, _ = open_font(self.lib, self.good)
        self.assertEqual(rc, 0)
        self.assertEqual((f.px, f.ascent, f.descent, f.n), (16, 13, 3, 7))

    def test_open_rejects_truncated_and_bad_magic(self):
        for cut in (0, 3, 15, 16, 20, len(self.good) - 1):
            with self.subTest(cut=cut):
                self.assertEqual(open_font(self.lib, self.good[:cut])[0], E_BAD)
        bad = bytearray(self.good)
        bad[0] = ord("X")
        self.assertEqual(open_font(self.lib, bad)[0], E_BAD)
        ver = bytearray(self.good)
        ver[4] = 2
        self.assertEqual(open_font(self.lib, ver)[0], E_BAD)

    def test_open_rejects_a_table_that_points_outside_the_file(self):
        data = bytearray(synthetic_font(lambda c: 16, "ab"))
        data[12:16] = (1000).to_bytes(4, "little")                       # 字數比檔案放得下的多
        self.assertEqual(open_font(self.lib, data)[0], E_BAD)
        big = ewfont.pack_ewf(16, 13, 3, [(65, 8, 8, 8, 0, 0, bytes(8))])
        bad = bytearray(big)
        bad[16 + 4:16 + 8] = (5).to_bytes(4, "little")                   # 點陣偏移指到檔尾之外
        self.assertEqual(open_font(self.lib, bad)[0], E_BAD)
        unsorted = bytearray(synthetic_font(lambda c: 16, "ab"))
        unsorted[16:20], unsorted[29:33] = unsorted[29:33], unsorted[16:20]   # 碼點沒有遞增
        self.assertEqual(open_font(self.lib, unsorted)[0], E_BAD)

    @unittest.skipUnless(shutil.which("gcc"), "需要 gcc")
    def test_corrupt_files_never_read_or_write_out_of_bounds(self):
        """壞檔（每一種截斷長度、隨機翻轉）＋輸出緩衝都緊貼 PROT_NONE 保護頁：越界一個位元組就 SIGSEGV；有 ASan 的機器再用 ASan／UBSan 編一次。"""
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="ewf-fuzz-") as d:
            d = Path(d)
            font = d / "t.ewf"
            chars = "電子紙中文第二行abc end"
            glyphs = [(ord(c), 8, 8, 8, 0, 0, bytes(range(8))) for c in sorted(set(chars), key=ord)]
            font.write_bytes(ewfont.pack_ewf(16, 13, 3, glyphs))
            srcs = [str(ROOT / "tests" / "c" / "ew_font_fuzz.c"), str(ROOT / "firmware" / "ew_font" / "ew_font.c")]
            variants = [("guard", ["-O1"])]
            probe = subprocess.run(["gcc", "-fsanitize=address,undefined", "-x", "c", "-", "-o", str(d / "probe")], input="int main(void){return 0;}",
                                   capture_output=True, text=True)
            if probe.returncode == 0:
                variants.append(("asan", ["-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]))
            for name, flags in variants:
                with self.subTest(variant=name):
                    exe = d / ("fuzz-" + name)
                    r = subprocess.run(["gcc", "-std=gnu11", "-g", "-Wall", "-Wextra", *flags, "-I" + str(ROOT / "firmware" / "ew_font"), *srcs, "-o", str(exe)],
                                       capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr[-1500:])
                    out = subprocess.run([str(exe), str(font)], capture_output=True, text=True)
                    self.assertEqual(out.returncode, 0, "%s rc=%s %s" % (name, out.returncode, out.stderr[-1500:]))
                    self.assertIn("OK opened=", out.stdout)


class Pick(unittest.TestCase):
    def test_pick_nearest_px(self):
        lib = load_lib()
        fonts = []
        for px in (16, 28):
            rc, f, buf = open_font(lib, synthetic_font(lambda c: 8, "a", px=px))
            fonts.append((f, buf))
        arr = (ctypes.POINTER(Font) * 2)(*[ctypes.pointer(f) for f, _ in fonts])
        s = FontSet(arr, 2)
        for px, want in ((20, 16), (22, 16), (23, 28), (100, 28), (1, 16), (16, 16), (28, 28)):
            with self.subTest(px=px):
                self.assertEqual(lib.ew_font_pick(ctypes.byref(s), px).contents.px, want)
        self.assertFalse(lib.ew_font_pick(ctypes.byref(FontSet(None, 0)), 16))


class Wrapping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = load_lib()
        cls.spec = json.loads(VECTORS.read_text(encoding="utf-8"))

    def advance_of(self, c):
        a = self.spec["advance"]
        if c in a["overrides"]:
            return a["overrides"][c]
        if c == " ":
            return a["space"]
        return a["ascii"] if ord(c) < 0x2E80 else a["cjk"]

    def test_there_are_enough_vectors(self):
        self.assertGreaterEqual(len(self.spec["vectors"]), 20)

    def test_wrap_vectors_shared_with_hub(self):
        measure_str = lambda s: sum(self.advance_of(c) for c in s)  # noqa: E731
        for v in self.spec["vectors"]:
            with self.subTest(v["name"]):
                self.assertEqual(raster.wrap_lines(v["text"], measure_str, v["max_width"]), v["lines"], "Hub 版和向量不同")
                rc, f, _ = open_font(self.lib, synthetic_font(self.advance_of, v["text"] + " "))
                self.assertEqual(rc, 0)
                lines, out = measure(self.lib, f, v["text"], v["max_width"])
                self.assertEqual(lines, v["lines"], "裝置版和 Hub 版切在不同位置")
                self.assertEqual(out.n, len(v["lines"]))
                self.assertEqual(out.height, out.n * 16)
                self.assertEqual(out.missing, 0)
                widths = [measure_str(l) for l in v["lines"]]
                self.assertEqual(out.width, max(widths))

    def test_hub_render_still_uses_the_same_wrapping(self):
        self.assertTrue(callable(raster.wrap_lines))
        src = (ROOT / "sim" / "raster.py").read_text(encoding="utf-8")
        self.assertIn("wrap_lines(text, font.getlength, max_width)", src)
        self.assertNotIn("def _wrap", src)

    def test_line_array_is_optional_and_capped(self):
        rc, f, _ = open_font(self.lib, synthetic_font(self.advance_of, "電子紙螢幕"))
        raw = "電子紙螢幕".encode()
        out = Layout(None, 0, 0, 0, 0, 0)
        self.assertEqual(self.lib.ew_text_measure(ctypes.byref(f), raw, len(raw), 32, ctypes.byref(out)), 0)
        self.assertEqual(out.n, 3)
        lines, out = measure(self.lib, f, "電子紙螢幕", 32, cap=2)
        self.assertEqual((out.n, lines), (3, ["電子", "紙螢"]))


class Rendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = load_lib()

    def test_missing_glyph_draws_box_and_counts(self):
        rc, f, _ = open_font(self.lib, synthetic_font(lambda c: 16, "A", px=16))
        rc, w, h, miss, bits = render(self.lib, f, "\U00020000", 100)
        self.assertEqual((rc, miss), (0, 1))
        self.assertEqual((w, h), (16, 16))
        rows = [bits[y * 2:y * 2 + 2] for y in range(16)]
        inked = [y for y, r in enumerate(rows) if any(r)]
        self.assertGreaterEqual(len(inked), 8)                       # 方框有高度
        top, bottom = rows[inked[0]], rows[inked[-1]]
        self.assertEqual(top, bottom)                                # 上下邊相同（一整條橫線）
        self.assertGreater(bin(int.from_bytes(top, "big")).count("1"), 8)
        mid = rows[inked[len(inked) // 2]]
        self.assertEqual(bin(int.from_bytes(mid, "big")).count("1"), 2)   # 中間列只有左右兩個點
        self.assertEqual(render(self.lib, f, "A\U00020000\U00020001", 100)[3], 2)

    def test_bad_utf8_is_a_missing_glyph_not_a_crash(self):
        rc, f, _ = open_font(self.lib, synthetic_font(lambda c: 8, "ab"))
        raw = b"a\xff\xe9\x9bb"
        buf = (ctypes.c_uint8 * 256)()
        w, h, miss = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        self.assertEqual(self.lib.ew_text_render(ctypes.byref(f), raw, len(raw), 200, buf, 256, ctypes.byref(w), ctypes.byref(h), ctypes.byref(miss)), 0)
        self.assertEqual(miss.value, 3)       # \xff、被截斷的 \xe9、\x9b

    def test_too_large_never_writes_past_cap(self):
        rc, f, _ = open_font(self.lib, synthetic_font(lambda c: 16, "電子紙"))
        for cap in (0, 1, 5, 31):
            with self.subTest(cap=cap):
                rc, w, h, miss, bits = render(self.lib, f, "電子紙", 100, cap=cap, sentinel=0xA5)
                self.assertEqual(rc, E_TOO_LARGE)
                self.assertEqual(bits[cap:], bytes([0xA5]) * 8)              # 哨兵沒被動
                self.assertEqual(bits[:cap], bytes(cap))                     # 連緩衝本身也沒被動
        rc, w, h, miss, bits = render(self.lib, f, "電子紙", 100, cap=96, sentinel=0xA5)   # 剛好：48 px 寬＝6 byte × 16 列
        self.assertEqual((rc, w, h), (0, 48, 16))
        self.assertEqual(bits[96:], bytes([0xA5]) * 8)

    @unittest.skipUnless(can_render(), "需要 Pillow 與 Noto Sans CJK TC Bold")
    def test_glyph_bits_match_pillow(self):
        from PIL import Image, ImageDraw, ImageFont
        path, idx = ewfont.find_bold_font()
        for px in (16, 28):
            chars = sorted(set("電子紙螢幕顯示離線中文設定首頁全部應用待機關機通知時間日期星期一二三四五六七八九十ABCxyz0123456789:/.%-（），。！？"), key=ord)
            data, info = ewfont.generate(px, chars)
            rc, f, _ = open_font(self.lib, data)
            self.assertEqual(rc, 0)
            font = ImageFont.truetype(path, px, index=idx)
            asc, desc = font.getmetrics()
            for ch in chars[:50] + chars[-10:]:
                with self.subTest(px=px, ch=ch):
                    rc, w, h, miss, bits = render(self.lib, f, ch, 1000)
                    adv = max(1, round(font.getlength(ch)))
                    self.assertEqual((rc, w, h, miss), (0, adv, asc + desc, 0))
                    im = Image.new("1", (w, h), 0)
                    d = ImageDraw.Draw(im)
                    d.fontmode = "1"
                    d.text((0, 0), ch, font=font, fill=1)
                    self.assertEqual(bits[:len(im.tobytes())], im.tobytes())

    @unittest.skipUnless(can_render(), "需要 Pillow 與 Noto Sans CJK TC Bold")
    def test_a_line_of_text_has_ink_and_two_lines_stack(self):
        data, _ = ewfont.generate(16, sorted("電子紙abc ", key=ord))
        rc, f, _ = open_font(self.lib, data)
        rc, w, h, miss, bits = render(self.lib, f, "電子紙abc", 1000)
        self.assertEqual((rc, miss), (0, 0))
        self.assertGreater(sum(bin(b).count("1") for b in bits), 100)
        rc, w2, h2, _, bits2 = render(self.lib, f, "電子紙\n電子紙", 1000)
        self.assertEqual(h2, 2 * h)
        stride = (w2 + 7) // 8
        half = stride * (h2 // 2)
        self.assertEqual(bits2[:half], bits2[half:half * 2])


@unittest.skipUnless(can_render(), "需要 Pillow 與 Noto Sans CJK TC Bold")
class Tool(unittest.TestCase):
    def test_tool_output_round_trips_and_is_deterministic(self):
        chars = sorted("電子紙abc 12:34", key=ord)
        a, info = ewfont.generate(16, chars)
        b, _ = ewfont.generate(16, chars)
        self.assertEqual(a, b)
        p = ewfont.parse_ewf(a)
        self.assertEqual(sorted(p["glyphs"]), [ord(c) for c in chars])
        self.assertEqual(p["px"], 16)
        space = p["glyphs"][32]
        self.assertEqual((space["w"], space["h"], space["bits"]), (0, 0, b""))

    def test_a_char_the_font_lacks_is_an_error_not_a_blank_glyph(self):
        with self.assertRaises(ewfont.FontError):
            ewfont.generate(16, [chr(0xE000)])

    def test_std_charset_has_big5_ascii_punct_and_everything_in_sysapps(self):
        cs = ewfont.charset_std()
        self.assertGreaterEqual(len(cs), 5401)
        self.assertEqual(cs, sorted(cs, key=ord))
        for c in "一電的，。「」（）0Az ~":
            self.assertIn(c, cs)
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="ewf-sys-") as d:
            (Path(d) / "x").mkdir()
            (Path(d) / "x" / "main.lua").write_text('-- 鬱\nlocal t = "龘"\n', encoding="utf-8")
            (Path(d) / "x" / "app.toml").write_text('name = "饕餮"\n', encoding="utf-8")
            cs2 = ewfont.charset_std(d)
            for c in "鬱龘饕餮":
                self.assertIn(c, cs2)

    def test_capped_charset_keeps_the_required_chars_and_big5_order(self):
        cs = ewfont.charset_std(count=3000)
        self.assertEqual(len(cs), 3000)
        for c in "一的，。0Az":
            self.assertIn(c, cs)

    def test_digits_set_is_only_digits_and_clock_punctuation(self):
        self.assertEqual("".join(ewfont.charset_digits()), " %-./0123456789:")

    def test_real_fonts_fit_the_flash_budget_and_cover_the_charset(self):
        for px, chars, budget in ((16, ewfont.charset_std(), 400_000), (28, ewfont.charset_std(), 900_000), (96, ewfont.charset_digits(), 40_000)):
            data, info = ewfont.generate(px, chars)
            with self.subTest(px=px):
                self.assertLess(len(data), budget, len(data))
                self.assertEqual(info["glyphs"], len(chars))
                lib = load_lib()
                rc, f, _ = open_font(lib, data)
                self.assertEqual(rc, 0)

    def test_charset_covers_sysapps(self):
        d = ROOT / "firmware" / "sysapps"
        if not d.is_dir():
            self.skipTest("firmware/sysapps/ 還沒有（T7 起生效）")
        cs = set(ewfont.charset_std())
        for p in sorted(d.rglob("*")):
            if p.suffix in (".lua", ".toml"):
                for c in p.read_text(encoding="utf-8"):
                    if c not in "\n\r\t":
                        self.assertIn(c, cs, "%s 裡的 %r 不在字集裡" % (p, c))


MAIN = ROOT / "firmware" / "idf" / "metalio" / "main"


@unittest.skipUnless(can_render() and shutil.which("gcc"), "需要 Pillow、Noto Sans CJK TC Bold 與 gcc")
class BootCardOnTheHost(unittest.TestCase):
    """開機測試圖的三行中文（font_card.c）：用真的字型檔在主機上編起來，交給場景渲染器畫，確認三行都進得去、畫得出墨。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ewf-card-"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        for px, cs in ((16, "std"), (28, "std"), (96, "digits")):
            r = subprocess.run([sys.executable, str(ROOT / "tools" / "ewfont.py"), "build", "--px", str(px), "--set", cs, "--out", str(cls.tmp / ("f%d.ewf" % px))],
                               capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        (cls.tmp / "ew_fonts.h").write_text('#include "ew_font.h"\n#ifdef __cplusplus\nextern "C" {\n#endif\nint ew_fonts_init(void);\nconst ew_font_set *ew_fonts_text(void);\n'
                                           'const ew_font *ew_fonts_digits(void);\n#ifdef __cplusplus\n}\n#endif\n')
        (cls.tmp / "fonts_host.c").write_text(r'''
#include <stdio.h>
#include <stdlib.h>
#include "ew_fonts.h"
static ew_font f16, f28, f96;
static const ew_font *ptrs[2];
static ew_font_set set = {ptrs, 2};
static uint8_t *slurp(const char *p, size_t *n) {
    FILE *f = fopen(p, "rb"); fseek(f, 0, SEEK_END); *n = (size_t)ftell(f); fseek(f, 0, SEEK_SET);
    uint8_t *b = malloc(*n); if (fread(b, 1, *n, f) != *n) exit(2); fclose(f); return b;
}
int ew_fonts_init(void) {
    size_t n; const char *d = getenv("EWF_DIR"); char path[512];
    snprintf(path, sizeof path, "%s/f16.ewf", d); uint8_t *a = slurp(path, &n); if (ew_font_open(&f16, a, n)) return -1;
    snprintf(path, sizeof path, "%s/f28.ewf", d); a = slurp(path, &n); if (ew_font_open(&f28, a, n)) return -1;
    snprintf(path, sizeof path, "%s/f96.ewf", d); a = slurp(path, &n); if (ew_font_open(&f96, a, n)) return -1;
    ptrs[0] = &f16; ptrs[1] = &f28;
    return 0;
}
const ew_font_set *ew_fonts_text(void) { return &set; }
const ew_font *ew_fonts_digits(void) { return &f96; }
''')
        (cls.tmp / "harness.c").write_text(r'''
#include <stdio.h>
#include <string.h>
#include "font_card.h"
#include "weave_contract.h"
static weave_element els[32];
static uint8_t fb[480 * 800];
int main(void) {
    static const char *const pal[] = {"white", "black"};
    static const char *const tiers[] = {"small"};
    weave_spec spec = {480, 800, pal, 2, tiers, 1, 128, 48000, 0};
    unsigned n = font_card_add(els, 0, 32, 480, 800), i;
    weave_scene sc = {"white", els, n};
    weave_status w = weave_render(&spec, &sc, fb, sizeof(fb));
    printf("n=%u render=%d\n", n, (int)w.code);
    for (i = 0; i < n; i++) {
        unsigned ink = 0, x, y;
        for (y = 0; y < (unsigned)els[i].h; y++) for (x = 0; x < (unsigned)els[i].w; x++) ink += fb[(els[i].y + y) * 480 + els[i].x + x] == 1;
        printf("E %d %d %d %d ink=%u\n", (int)els[i].x, (int)els[i].y, (int)els[i].w, (int)els[i].h, ink);
    }
    printf("full n=%u\n", font_card_add(els, 31, 32, 480, 800));
    return 0;
}
''')
        gen = ROOT / "build" / "gen"
        if not (gen / "weave_contract.h").exists():
            subprocess.run(["make", "-s", "gen"], cwd=ROOT, check=True)
        exe = cls.tmp / "card"
        r = subprocess.run(["gcc", "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-I" + str(cls.tmp), "-I" + str(MAIN), "-I" + str(ROOT / "firmware" / "ew_font"),
                            "-I" + str(ROOT / "scene"), "-I" + str(gen), str(MAIN / "font_card.c"), str(cls.tmp / "fonts_host.c"), str(ROOT / "firmware" / "ew_font" / "ew_font.c"),
                            str(cls.tmp / "harness.c"), str(ROOT / "scene" / "weave_scene.c"), str(ROOT / "scene" / "font_data.c"), "-o", str(exe)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        env = {"EWF_DIR": str(cls.tmp)}
        cls.out = subprocess.run([str(exe)], capture_output=True, text=True, env=env, check=True).stdout.splitlines()

    def test_three_lines_fit_their_buffers_and_the_renderer_accepts_them(self):
        self.assertEqual(self.out[0], "n=3 render=0")

    def test_every_line_has_ink_and_stays_on_the_page_below_the_centre_text(self):
        for l in self.out[1:4]:
            _, x, y, w, h, ink = l.split()
            x, y, w, h, ink = int(x), int(y), int(w), int(h), int(ink.split("=")[1])
            self.assertGreater(ink, 50, l)
            self.assertGreaterEqual(x, 0)
            self.assertLessEqual(x + w, 480)
            self.assertGreaterEqual(y, 480)
            self.assertLessEqual(y + h, 800 - 16 - 24)     # 下緣的 L 形與 BL／BR 標籤之上

    def test_a_full_element_array_is_left_alone(self):
        self.assertEqual(self.out[4], "full n=32")

    def test_app_main_only_gains_the_call_and_the_include(self):
        a = (MAIN / "app_main.cpp").read_text(encoding="utf-8")
        self.assertEqual(a.count("font_card_add("), 1)
        self.assertIn("font_card.h", a)


class LicenseAndDocs(unittest.TestCase):
    def test_license_and_design_updated(self):
        lic = (ROOT / "firmware" / "fonts" / "LICENSE-font").read_text(encoding="utf-8")
        self.assertIn("SIL OPEN FONT LICENSE Version 1.1", lic)
        self.assertIn("Noto Sans CJK", lic)
        self.assertIn("Copyright", lic)
        design = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        para = next(l for l in design.splitlines() if "`raster.text` capability" in l)
        self.assertIn("the provider can be the host or a device", para)
        self.assertIn("compiled into the firmware image", para)

    def test_spec_says_fallback_font_is_in_the_firmware_image(self):
        spec = (ROOT / "SPEC-METALIO.md").read_text(encoding="utf-8")
        item = next(l for l in spec.splitlines() if l.startswith("6. **中文離線顯示**"))
        self.assertIn("編進韌體映像", item)
        self.assertNotIn("flash `sys` 分區放一份精簡備用字型", item)

    def test_font_files_are_not_in_git_and_the_font_itself_is_not_copied(self):
        files = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True).stdout.splitlines()
        self.assertEqual([f for f in files if f.endswith((".ewf", ".ttc", ".ttf", ".otf"))], [])
        self.assertTrue((ROOT / "firmware" / "fonts" / "README.md").is_file())
        readme = (ROOT / "firmware" / "fonts" / "README.md").read_text(encoding="utf-8")
        for needle in ("16", "28", "96", "tools/ewfont.py", "Big5", "sha256", "Bold"):
            self.assertIn(needle, readme, needle)

    def test_the_old_m0_font_tool_is_gone(self):
        self.assertFalse((ROOT / "tools" / "m0_font_subset.py").exists())
        self.assertFalse((ROOT / "firmware" / "idf" / "metalio" / "main" / "m0_font.h").exists())

    def test_ew_font_is_portable(self):
        for p in (ROOT / "firmware" / "ew_font").rglob("*"):
            if p.suffix in (".c", ".h"):
                t = re.sub(r"/\*.*?\*/", "", p.read_text(encoding="utf-8"), flags=re.S)
                for bad in ("esp_", "freertos", "molt", "malloc", "<stdio.h>", "heap_caps", "FreeRTOS"):
                    self.assertNotIn(bad, t, "%s 不該出現 %s" % (p.name, bad))


if __name__ == "__main__":
    unittest.main()
