"""raster.text 的提供者：Pillow＋系統的 Noto Sans CJK TC，排版成 1 bpp 遮罩（ADR-0013 的做法）。"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
]
MAX_CHARS, MIN_PX, MAX_PX, MAX_WIDTH = 256, 8, 128, 2048


class RasterError(Exception):
    pass


def wrap_lines(text, advance, max_width):
    """斷行（純函式）：逐字放，放不下時在最後一個空白斷、沒有空白就在這個字斷；'\n' 強制換行。

    advance 是 callable：給一段文字回它的寬度（Hub 傳 font.getlength）。裝置端的 C 版（firmware/ew_font 的 ew_text_measure）
    和這個函式在 tests/data/raster_wrap_vectors.json 的向量上切在同一個位置（字距相加時）。
    """
    lines = []
    for para in text.split("\n"):
        cur = ""
        for ch in para:
            if advance(cur + ch) <= max_width or not cur:
                cur += ch
                continue
            cut = cur.rfind(" ")
            if cut > 0 and ch != " ":
                lines.append(cur[:cut])
                cur = cur[cut + 1:] + ch
            else:
                lines.append(cur)
                cur = ch.lstrip(" ")
        lines.append(cur)
    return lines


def find_font():
    """回傳 (路徑, ttc 內 Noto Sans CJK TC 的索引)；找不到回傳 None。"""
    for path in FONT_CANDIDATES:
        if not Path(path).exists():
            continue
        for index in range(8):
            try:
                f = ImageFont.truetype(path, 16, index=index)
            except OSError:
                break
            fam = f.getname()[0]
            if fam.startswith("Noto Sans CJK") and fam.endswith("TC"):
                return path, index
    return None


class RasterText:
    def __init__(self):
        self.font = find_font()
        self._cache = {}

    def available(self):
        return self.font is not None

    def _font(self, px):
        if px not in self._cache:
            self._cache[px] = ImageFont.truetype(self.font[0], px, index=self.font[1])
        return self._cache[px]

    def render(self, text, px, max_width):
        if not self.available():
            raise RasterError("unavailable: 這台主機沒有 Noto Sans CJK TC")
        if not text or len(text) > MAX_CHARS:
            raise RasterError("bad_text: 文字長度要在 1–%d 之間" % MAX_CHARS)
        if not MIN_PX <= px <= MAX_PX or not 1 <= max_width <= MAX_WIDTH:
            raise RasterError("bad_size: px 要在 %d–%d、max_width 要在 1–%d" % (MIN_PX, MAX_PX, MAX_WIDTH))
        font = self._font(px)
        lines = wrap_lines(text, font.getlength, max_width)
        asc, desc = font.getmetrics()
        lh = asc + desc
        w = max(math.ceil(font.getlength(line)) for line in lines)
        if w > max_width or w < 1:
            raise RasterError("too_wide: 放不進 max_width=%d（需要 %d）" % (max_width, w))
        h = lh * len(lines)
        im = Image.new("1", (w, h), 0)
        d = ImageDraw.Draw(im)
        d.fontmode = "1"
        for i, line in enumerate(lines):
            d.text((0, i * lh), line, font=font, fill=1)
        return {"w": w, "h": h, "bits": im.tobytes()}
