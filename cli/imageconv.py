"""照片轉成 display.scene 的 image 元素（B2）。全是純函式（沒有檔案、沒有全域狀態）：同樣的輸入一定得到同樣的位元組。

流程：縮放與裁切（cover 填滿裁邊、contain 整張放進去、剩下的空白用 palette 裡的白色）→ 以螢幕的「實拍色」
（spec.panel_rgb；沒有就用契約 [colors] 的理想 RGB）為目標，Floyd–Steinberg 抖動（或不抖動、取最近色）→ 索引打包成 bits。
bits 的格式和場景驗證器（scene/weave_scene.c 的 image）一致：每個像素是 palette 索引，bpp 位元（1、2、4），列優先、高位在左，
每列補齊到整個位元組；長度恰為 ceil(w*bpp/8)*h。
"""
import contract

from PIL import Image

FITS = ("cover", "contain")
DITHERS = ("fs", "none")
MAX_PALETTE = 16                 # bpp 最多 4 位元


class ImageConvError(ValueError):
    pass


def bpp_for(palette_len):
    """放得下 palette_len 個索引的最小 bpp（1、2、4）。"""
    if palette_len < 1 or palette_len > MAX_PALETTE:
        raise ImageConvError("palette 要有 1 到 %d 色（收到 %d）" % (MAX_PALETTE, palette_len))
    return 1 if palette_len <= 2 else (2 if palette_len <= 4 else 4)


def _hex_rgb(s):
    if not (isinstance(s, str) and len(s) == 7 and s[0] == "#"):
        raise ImageConvError("顏色要寫成 #rrggbb（收到 %r）" % (s,))
    try:
        return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))
    except ValueError:
        raise ImageConvError("顏色要寫成 #rrggbb（收到 %r）" % (s,)) from None


def target_colors(palette, panel_rgb=None):
    """palette 每個色名對應的 RGB：優先用實拍色 panel_rgb，沒有就用契約 [colors] 的理想色。"""
    ideal = contract.load()["colors"]
    out = []
    for name in palette:
        src = (panel_rgb or {}).get(name, ideal.get(name))
        if src is None:
            raise ImageConvError("未知的顏色 %r" % (name,))
        out.append(_hex_rgb(src))
    return out


def _fit(im, w, h, fit, pad_rgb):
    im = im.convert("RGB")
    sw, sh = im.size
    if sw < 1 or sh < 1:
        raise ImageConvError("圖是空的")
    if fit == "cover":
        k = max(w / sw, h / sh)
        nw, nh = max(w, round(sw * k)), max(h, round(sh * k))
        im = im.resize((nw, nh), Image.LANCZOS)
        left, top = (nw - w) // 2, (nh - h) // 2
        return im.crop((left, top, left + w, top + h))
    k = min(w / sw, h / sh)
    nw, nh = max(1, min(w, round(sw * k))), max(1, min(h, round(sh * k)))
    im = im.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGB", (w, h), pad_rgb)
    canvas.paste(im, ((w - nw) // 2, (h - nh) // 2))
    return canvas


def to_indices(im, palette, panel_rgb=None, size=None, fit="cover", dither="fs"):
    """回傳 (w, h, 索引 bytes，每像素一個，列優先)。size＝(w, h)，不給就用原圖大小。"""
    if fit not in FITS:
        raise ImageConvError("fit 只能是 %s（收到 %r）" % ("、".join(FITS), fit))
    if dither not in DITHERS:
        raise ImageConvError("dither 只能是 %s（收到 %r）" % ("、".join(DITHERS), dither))
    bpp_for(len(palette))
    w, h = size if size else im.size
    if w < 1 or h < 1:
        raise ImageConvError("尺寸要是正數（收到 %dx%d）" % (w, h))
    rgb = target_colors(palette, panel_rgb)
    pad = rgb[palette.index("white")] if "white" in palette else rgb[0]
    src = _fit(im, w, h, fit, pad)
    pal = Image.new("P", (1, 1))
    flat = []
    for c in rgb:
        flat += list(c)
    flat += list(rgb[0]) * (256 - len(rgb))      # 補滿 256 色（用第 0 色；下面把超出的索引收回來）
    pal.putpalette(flat)
    q = src.quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG if dither == "fs" else Image.Dither.NONE)
    raw = q.tobytes()
    n = len(rgb)
    if max(raw, default=0) >= n:                  # 補的那些色和第 0 色相同：被選中就當第 0 色
        raw = bytes(0 if v >= n else v for v in raw)
    return w, h, raw


def pack(indices, w, h, bpp):
    """每像素一個索引 → 打包（列優先、高位在左、每列補齊到位元組）。"""
    if bpp not in (1, 2, 4):
        raise ImageConvError("bpp 只能是 1、2、4")
    if len(indices) != w * h:
        raise ImageConvError("像素數和寬高對不上")
    stride = (w * bpp + 7) // 8
    out = bytearray(stride * h)
    per = 8 // bpp
    for y in range(h):
        row = indices[y * w:(y + 1) * w]
        base = y * stride
        for x, v in enumerate(row):
            out[base + x // per] |= (v & ((1 << bpp) - 1)) << (8 - bpp * (x % per + 1))
    return bytes(out)


def unpack(bits, w, h, bpp):
    """pack 的反運算（測試與預覽用）。"""
    stride = (w * bpp + 7) // 8
    per, mask = 8 // bpp, (1 << bpp) - 1
    out = bytearray()
    for y in range(h):
        base = y * stride
        for x in range(w):
            out.append((bits[base + x // per] >> (8 - bpp * (x % per + 1))) & mask)
    return bytes(out)


def convert(im, palette, panel_rgb=None, size=None, fit="cover", dither="fs", x=0, y=0):
    """回傳 display.scene 的 image 元素（dict，bits 是 bytes）。"""
    w, h, idx = to_indices(im, palette, panel_rgb, size, fit, dither)
    bpp = bpp_for(len(palette))
    return {"kind": "image", "x": x, "y": y, "w": w, "h": h, "bpp": bpp, "bits": pack(idx, w, h, bpp)}
