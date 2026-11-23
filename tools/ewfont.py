#!/usr/bin/python3
"""EWF1 點陣字型檔的產生工具（主機端；韌體端的讀取在 firmware/ew_font）。

從可再散布的 CJK 字型（Noto Sans CJK TC Bold，SIL OFL 1.1；和 Hub 的 raster.text 同一個字型與同一種 1 bpp 無反鋸齒點陣化）
產生裝置離線顯示用的點陣字型檔。不複製字型檔本身，只輸出點陣子集（衍生物）；授權在 firmware/fonts/LICENSE-font。

子命令：
  build  --px N --set std|digits|m0 --out FILE.ewf   產生字型檔（--set std＝Big5 第一字面＋ASCII＋全形標點＋系統 app 用到的字）
  m0-text --out FILE.c                                把 M0 試驗頁的 600 字原文輸出成 C 檔（docs/metalio-m0-bench.md 是唯一來源）
  charset --set std                                   印出字集（除錯用）

EWF1 檔案格式（小端序）：
  檔頭 16 bytes：magic "EWF1"、version u16（=1）、px u16、ascent u16、descent u16、字數 u32。
  字表：每字 13 bytes，依碼點嚴格遞增：cp u32、bitmap 偏移 u32（相對點陣區起點）、advance u8、w u8、h u8、x_off i8、y_off i8。
    x_off、y_off 是點陣左上角相對「筆位置、行盒頂端」的位移（行盒高 = ascent + descent）；w＝h＝0 的字（空白）沒有點陣。
  點陣區：1 bpp、MSB 在左、每列補齊到整個位元組、1＝墨；一個字佔 ceil(w/8)*h bytes。
只用標準函式庫加 Pillow（用 /usr/bin/python3）。
"""
import argparse
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MAGIC = b"EWF1"
VERSION = 1
HEADER = struct.Struct("<4sHHHHI")
ENTRY = struct.Struct("<IIBBBbb")
DOC = ROOT / "docs" / "metalio-m0-bench.md"
SYSAPPS = ROOT / "firmware" / "sysapps"
TEXT_RE = re.compile(r"<!-- m0-text:start -->\n(.*?)\n<!-- m0-text:end -->", re.S)
# 全形標點與符號（Noto Sans CJK TC 都有）：標點、括號、數學符號、全形的數字與冒號等系統畫面可能出現的字
FULLWIDTH_PUNCT = ("，。、；：！？「」『』（）《》〈〉【】〔〕—…・～"
                   "％＋－＝／＼＆＠＃＄＊＜＞｜（）０１２３４５６７８９"
                   "℃°±×÷←↑→↓○●□■△▲▽▼★☆")
DIGITS_SET = "0123456789:/.%- "
NOTDEF_PROBE = 0x0378          # 沒有指派的碼點：字型畫它就是 .notdef，用來偵測「字集裡有字型沒有的字」
M0_COUNT = 3000


class FontError(Exception):
    pass


# ------------------------------------------------------------------ 字集

def big5_level1():
    """Big5 第一字集（0xA440–0xC67E，常用 5,401 字）的字，依編碼順序。"""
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


def sysapps_chars(sysapps_dir=None):
    """firmware/sysapps/ 底下所有 .lua／.toml 出現的字（系統畫面用到的字一定要有）；目錄不存在就是空集合。"""
    d = Path(sysapps_dir) if sysapps_dir else SYSAPPS
    chars = set()
    if d.is_dir():
        for p in sorted(d.rglob("*")):
            if p.is_file() and p.suffix in (".lua", ".toml"):
                chars |= {c for c in p.read_text(encoding="utf-8") if c not in "\n\r\t" and ord(c) >= 0x20}
    return chars


def ascii_set():
    return {chr(c) for c in range(0x20, 0x7F)}


def charset_std(sysapps_dir=None, count=None):
    """std 字集：ASCII＋全形標點＋系統 app 用到的字，再補 Big5 第一字面（依編碼順序）。count＝總字數上限（None＝全收）。依碼點排序回傳。"""
    must = ascii_set() | set(FULLWIDTH_PUNCT) | sysapps_chars(sysapps_dir)
    if count is not None and len(must) > count:
        raise FontError("必要的字已經 %d 個，超過上限 %d" % (len(must), count))
    chars = set(must)
    for c in big5_level1():
        if count is not None and len(chars) >= count:
            break
        chars.add(c)
    return sorted(chars, key=ord)


def charset_digits():
    return sorted(DIGITS_SET, key=ord)


def read_m0_text(doc=DOC):
    m = TEXT_RE.search(Path(doc).read_text(encoding="utf-8"))
    if not m:
        raise FontError("%s 裡找不到 <!-- m0-text:start --> … <!-- m0-text:end --> 區塊" % doc)
    return m.group(1)


def charset_m0(count=M0_COUNT, doc=DOC):
    """M0 試驗用：600 字原文＋ASCII＋全形標點，再從 Big5 補到 count 字。"""
    must = {c for c in read_m0_text(doc) if c != "\n"} | ascii_set() | set(FULLWIDTH_PUNCT)
    if len(must) > count:
        raise FontError("原文與標點已經 %d 字，超過目標 %d 字" % (len(must), count))
    chars = set(must)
    for c in big5_level1():
        if len(chars) >= count:
            break
        chars.add(c)
    return sorted(chars, key=ord)


# ------------------------------------------------------------------ 檔案格式

def pack_ewf(px, ascent, descent, glyphs):
    """glyphs：[(cp, adv, w, h, x_off, y_off, bits)]，bits 長度要等於 ceil(w/8)*h。回傳 bytes。"""
    glyphs = sorted(glyphs, key=lambda g: g[0])
    table = bytearray()
    bitmaps = bytearray()
    prev = -1
    for cp, adv, w, h, xo, yo, bits in glyphs:
        if cp <= prev:
            raise FontError("碼點重複或未遞增：U+%04X" % cp)
        if not (0 <= adv <= 255 and 0 <= w <= 255 and 0 <= h <= 255 and -128 <= xo <= 127 and -128 <= yo <= 127):
            raise FontError("U+%04X 的尺寸超出欄位範圍（adv=%d w=%d h=%d x_off=%d y_off=%d）" % (cp, adv, w, h, xo, yo))
        if len(bits) != ((w + 7) // 8) * h:
            raise FontError("U+%04X 的點陣長度不對" % cp)
        table += ENTRY.pack(cp, len(bitmaps), adv, w, h, xo, yo)
        bitmaps += bits
        prev = cp
    return HEADER.pack(MAGIC, VERSION, px, ascent, descent, len(glyphs)) + bytes(table) + bytes(bitmaps)


def parse_ewf(data):
    """讀回來（測試與除錯用）：回傳 {px, ascent, descent, glyphs: {cp: dict}}。"""
    magic, ver, px, asc, desc, n = HEADER.unpack_from(data, 0)
    if magic != MAGIC or ver != VERSION:
        raise FontError("不是 EWF1 檔")
    base = HEADER.size + n * ENTRY.size
    out = {}
    for i in range(n):
        cp, off, adv, w, h, xo, yo = ENTRY.unpack_from(data, HEADER.size + i * ENTRY.size)
        out[cp] = {"adv": adv, "w": w, "h": h, "x_off": xo, "y_off": yo, "bits": bytes(data[base + off: base + off + ((w + 7) // 8) * h])}
    return {"px": px, "ascent": asc, "descent": desc, "glyphs": out}


# ------------------------------------------------------------------ 點陣化（Pillow）

def find_bold_font(path=None):
    """回傳 (路徑, ttc 索引)：Noto Sans CJK TC Bold。找不到或不是 Bold 就報錯（Hub 的 raster.text 第一順位也是 Bold）。"""
    from PIL import ImageFont
    from sim import raster
    if path:
        cands = [(path, None)]
    else:
        found = raster.find_font()
        cands = [found] if found else []
    for p, idx in cands:
        indexes = [idx] if idx is not None else range(16)
        for i in indexes:
            try:
                fam, style = ImageFont.truetype(p, 16, index=i).getname()
            except OSError:
                break
            if fam == "Noto Sans CJK TC" and style == "Bold":
                return p, i
    raise FontError("找不到 Noto Sans CJK TC Bold：用 --font 指定路徑（Fedora：dnf install google-noto-sans-cjk-fonts）")


def render_glyph(font, ch, ascent, descent, px):
    """一個字 → (adv, w, h, x_off, y_off, bits)。畫法與 sim/raster.py 相同（fontmode "1"、無反鋸齒），先畫在比字大的畫布再裁到墨的外框。"""
    from PIL import Image, ImageDraw
    adv = max(1, round(font.getlength(ch)))
    lh = ascent + descent
    m = px
    im = Image.new("1", (adv + 2 * m, lh + 2 * m), 0)
    d = ImageDraw.Draw(im)
    d.fontmode = "1"
    d.text((m, m), ch, font=font, fill=1)
    bb = im.getbbox()
    if bb is None:
        return adv, 0, 0, 0, 0, b""
    crop = im.crop(bb)
    return adv, crop.width, crop.height, bb[0] - m, bb[1] - m, crop.tobytes()


def generate(px, chars, font_path=None):
    """回傳 (ewf bytes, info)。字集裡有字型沒有的字（畫出來等於 .notdef）→ FontError。"""
    from PIL import Image, ImageDraw, ImageFont
    path, idx = find_bold_font(font_path)
    font = ImageFont.truetype(path, px, index=idx)
    ascent, descent = font.getmetrics()
    notdef = render_glyph(font, chr(NOTDEF_PROBE), ascent, descent, px)[5]
    glyphs = []
    missing = []
    for ch in chars:
        adv, w, h, xo, yo, bits = render_glyph(font, ch, ascent, descent, px)
        if ch != " " and w > 0 and bits == notdef and ch != chr(NOTDEF_PROBE):
            missing.append(ch)
            continue
        glyphs.append((ord(ch), adv, w, h, xo, yo, bits))
    if missing:
        raise FontError("字型裡沒有這些字：%s" % "".join(missing[:40]))
    data = pack_ewf(px, ascent, descent, glyphs)
    return data, {"glyphs": len(glyphs), "bytes": len(data), "font": path, "ascent": ascent, "descent": descent}


# ------------------------------------------------------------------ M0 試驗的原文 C 檔

def c_text(s):
    b = s.encode("utf-8")
    return "\n".join('    "' + "".join("\\x%02x" % c for c in b[i:i + 24]) + '"' for i in range(0, len(b), 24))


def m0_text_c(doc=DOC):
    text = read_m0_text(doc)
    return "\n".join(["/* 由 tools/ewfont.py m0-text 產生，不要手改（docs/metalio-m0-bench.md）。 */",
                      "/* 這一頁的原文（UTF-8，段落之間 \\n；%d 字）。 */" % len(text.replace("\n", "")),
                      "const char m0_text[] =", c_text(text) + ";", ""])


# ------------------------------------------------------------------ CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="產生 .ewf")
    b.add_argument("--px", type=int, required=True)
    b.add_argument("--set", choices=("std", "digits", "m0"), default="std")
    b.add_argument("--count", type=int, default=None, help="字數上限（std：依 Big5 順序截；m0 預設 3000）")
    b.add_argument("--sysapps", default=None, help="系統 app 目錄（預設 firmware/sysapps）")
    b.add_argument("--font", default=None)
    b.add_argument("--out", required=True)
    t = sub.add_parser("m0-text", help="輸出 M0 試驗頁的原文 C 檔")
    t.add_argument("--out", required=True)
    c = sub.add_parser("charset", help="印出字集")
    c.add_argument("--set", choices=("std", "digits", "m0"), default="std")
    c.add_argument("--count", type=int, default=None)
    c.add_argument("--sysapps", default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "m0-text":
            Path(a.out).write_text(m0_text_c(), encoding="utf-8")
            return 0
        if a.set == "std":
            chars = charset_std(a.sysapps, a.count)
        elif a.set == "digits":
            chars = charset_digits()
        else:
            chars = charset_m0(a.count or M0_COUNT)
        if a.cmd == "charset":
            print("".join(chars))
            return 0
        data, info = generate(a.px, chars, a.font)
    except FontError as e:
        print("錯誤：%s" % e, file=sys.stderr)
        return 1
    tmp = Path(a.out).with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(a.out)
    print("寫出 %s：%d 字、%d px、%d bytes（字型 %s）" % (a.out, info["glyphs"], a.px, info["bytes"], info["font"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
