#!/usr/bin/python3
"""M0 排版試驗用的點陣字型子集（docs/metalio-m0-bench.md）。

從可再散布的 CJK 字型（預設 Noto Sans CJK TC Regular，SIL OFL 1.1）產生測試用的點陣字型：3,000 字、20 px、1 bpp，輸出 C 檔。
字集＝文件裡 600 字原文用到的字（一定在）＋ ASCII ＋ 常用全形標點，再從 Big5 第一字集（0xA440 起的常用繁體字，編碼順序，不是字頻）補滿。
這只是為了量「排一頁中文」的成本；正式的常用字表是 M4 的事。

用法：/usr/bin/python3 tools/m0_font_subset.py --px 20 --out /var/tmp/m0_font.c
輸出的 C 檔實作 firmware/idf/metalio/main/m0_font.h 宣告的介面（字表依碼點排序，m0_text 是這一頁的原文）。
只用標準函式庫加 Pillow。
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "metalio-m0-bench.md"
FONT_CANDIDATES = [
    "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
FAMILY = "Noto Sans CJK TC"
FULLWIDTH_PUNCT = "，。、；：！？「」『』（）《》〈〉——…・～"
TEXT_RE = re.compile(r"<!-- m0-text:start -->\n(.*?)\n<!-- m0-text:end -->", re.S)


class FontError(Exception):
    pass


def read_text(doc=DOC):
    """文件裡標記區塊的原文（單一來源）：回傳含換行的字串。"""
    m = TEXT_RE.search(Path(doc).read_text(encoding="utf-8"))
    if not m:
        raise FontError("%s 裡找不到 <!-- m0-text:start --> … <!-- m0-text:end --> 區塊" % doc)
    return m.group(1)


def big5_level1():
    """Big5 第一字集（0xA440–0xC67E）的字，依編碼順序；解不出來的位置略過。"""
    out = []
    for hi in range(0xA4, 0xC7):
        for lo in list(range(0x40, 0x7F)) + list(range(0xA1, 0xFF)):
            if hi == 0xC6 and lo > 0x7E:
                break
            try:
                ch = bytes([hi, lo]).decode("big5")
            except UnicodeDecodeError:
                continue
            if len(ch) == 1:
                out.append(ch)
    return out


def charset(text, count):
    """原文用到的字 + ASCII + 全形標點，補滿 count 字（依 Big5 第一字集順序）。依碼點排序回傳。"""
    chars = {c for c in text if c != "\n"}
    chars |= {chr(c) for c in range(0x20, 0x7F)}
    chars |= set(FULLWIDTH_PUNCT)
    if len(chars) > count:
        raise FontError("原文與標點已經 %d 字，超過目標 %d 字" % (len(chars), count))
    for c in big5_level1():
        if len(chars) >= count:
            break
        chars.add(c)
    if len(chars) < count:
        raise FontError("補不滿 %d 字（只有 %d）" % (count, len(chars)))
    return sorted(chars, key=ord)


def advance(ch, px):
    """全形（CJK、全形標點）＝px；半形（ASCII）＝px//2。"""
    cp = ord(ch)
    return px // 2 if cp < 0x2E80 and cp not in (0x2014, 0x2026, 0x00B7) else px


def find_font(path, px):
    from PIL import ImageFont
    candidates = [path] if path else FONT_CANDIDATES
    for p in candidates:
        if not Path(p).exists():
            continue
        for i in range(0, 16):
            try:
                f = ImageFont.truetype(p, px, index=i)
            except OSError:
                break
            if f.getname()[0] == FAMILY and f.getname()[1] == "Regular":
                return p, f
        if path:
            raise FontError("%s 裡沒有 %s Regular" % (p, FAMILY))
    raise FontError("找不到 %s：用 --font 指定路徑（Fedora：dnf install google-noto-sans-cjk-fonts）" % FAMILY)


def render(font, ch, px):
    """一個字 → (寬, 高, 位元組)：1 bpp、MSB 在左、每列補齊到整個位元組、1＝墨。字元格＝advance×px，字在格子中央（middle-middle 錨點）。"""
    from PIL import Image, ImageDraw
    w = advance(ch, px)
    img = Image.new("L", (w, px), 0)
    ImageDraw.Draw(img).text((w / 2, px / 2), ch, font=font, fill=255, anchor="mm")
    stride = (w + 7) // 8
    out = bytearray(stride * px)
    pix = img.load()
    for y in range(px):
        for x in range(w):
            if pix[x, y] >= 128:
                out[y * stride + x // 8] |= 0x80 >> (x % 8)
    return w, px, bytes(out)


def c_text(s):
    """UTF-8 位元組一個個寫成 \\x 跳脫（避免編碼與三字母組的麻煩）。"""
    b = s.encode("utf-8")
    lines = []
    for i in range(0, len(b), 24):
        lines.append('    "' + "".join("\\x%02x" % c for c in b[i:i + 24]) + '"')
    return "\n".join(lines)


def generate(px, count, font_path=None, doc=DOC):
    text = read_text(doc)
    used, font = find_font(font_path, px)
    chars = charset(text, count)
    bitmaps = bytearray()
    glyphs = []
    for ch in chars:
        w, h, bits = render(font, ch, px)
        glyphs.append((ord(ch), len(bitmaps), w, h, advance(ch, px)))
        bitmaps += bits
    lines = [
        "/* 由 tools/m0_font_subset.py 產生，不要手改（docs/metalio-m0-bench.md）。",
        " * 字型：%s Regular（SIL Open Font License 1.1），取自 %s；%d 字、%d px、1 bpp。" % (FAMILY, used, len(glyphs), px),
        " * 字集：原文用到的字＋ASCII＋全形標點，再依 Big5 第一字集順序補滿（不是字頻）。*/",
        '#include "m0_font.h"',
        "",
        "const unsigned m0_font_px = %d;" % px,
        "const unsigned m0_font_glyph_count = %d;" % len(glyphs),
        "const unsigned m0_font_bitmap_bytes = %d;" % len(bitmaps),
        "",
        "const uint8_t m0_font_bitmaps[%d] = {" % len(bitmaps),
    ]
    for i in range(0, len(bitmaps), 24):
        lines.append("    " + ",".join("0x%02x" % b for b in bitmaps[i:i + 24]) + ",")
    lines += ["};", "", "const m0_glyph m0_font_glyphs[%d] = {" % len(glyphs)]
    for cp, off, w, h, adv in glyphs:
        lines.append("    {0x%04x, %d, %d, %d, %d, 0}," % (cp, off, w, h, adv))
    lines += ["};", "", "/* 這一頁的原文（UTF-8，段落之間 \\n；%d 字）。 */" % len(text.replace("\n", "")), "const char m0_text[] =", c_text(text) + ";", ""]
    return "\n".join(lines), {"glyphs": len(glyphs), "bitmap_bytes": len(bitmaps), "font": used, "text_chars": len(text.replace("\n", ""))}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--px", type=int, default=20, help="字級（像素，預設 20）")
    ap.add_argument("--count", type=int, default=3000, help="字數（預設 3000）")
    ap.add_argument("--font", default=None, help="字型檔（.ttc／.ttf；預設找 Noto Sans CJK TC Regular）")
    ap.add_argument("--doc", default=str(DOC), help="原文所在的文件（預設 docs/metalio-m0-bench.md）")
    ap.add_argument("--out", required=True, help="輸出的 C 檔（建議放 /var/tmp/m0_font.c；不進 git）")
    a = ap.parse_args(argv)
    try:
        src, info = generate(a.px, a.count, a.font, a.doc)
    except FontError as e:
        print("錯誤：%s" % e, file=sys.stderr)
        return 1
    Path(a.out).write_text(src, encoding="utf-8")
    print("寫出 %s：%d 字、點陣 %d bytes、原文 %d 字、字型 %s" % (a.out, info["glyphs"], info["bitmap_bytes"], info["text_chars"], info["font"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
