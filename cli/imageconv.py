"""Photo -> the image element of display.scene. All pure functions (no files, no global state): the same input always gives the same bytes.

Steps: scale and crop (cover fills and crops the edge, contain puts the whole picture in, the rest is white from the palette) -> dither toward the
screen's real colors (spec.panel_rgb; without it the contract's ideal RGB of [colors]) (fs = Floyd-Steinberg; photo = made for photos; none = no
dithering, nearest color) -> pack the indices into bits.
The format of bits is the one of the scene validator (image in scene/weave_scene.c): every pixel is a palette index of bpp bits (1, 2 or 4),
row-major, high bit on the left, each row padded to a whole byte; the length is exactly ceil(w*bpp/8)*h.
"""
import contract
from cli.lang import T

from PIL import Image, ImageEnhance, ImageOps

FITS = ("cover", "contain")
DITHERS = ("photo", "fs", "none")      # photo＝照片專用（相框預設）；fs＝Floyd–Steinberg 原樣；none＝不抖動
DEFAULT_DITHER = "photo"
MAX_PALETTE = 16                 # bpp 最多 4 位元


class ImageConvError(ValueError):
    pass


def bpp_for(palette_len):
    """The smallest bpp (1, 2, 4) that holds palette_len indices."""
    if palette_len < 1 or palette_len > MAX_PALETTE:
        raise ImageConvError(T("cli.imageconv.err.palette", max=MAX_PALETTE, n=palette_len))
    return 1 if palette_len <= 2 else (2 if palette_len <= 4 else 4)


def _hex_rgb(s):
    if not (isinstance(s, str) and len(s) == 7 and s[0] == "#"):
        raise ImageConvError(T("cli.imageconv.err.color", text=repr(s)))
    try:
        return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))
    except ValueError:
        raise ImageConvError(T("cli.imageconv.err.color", text=repr(s))) from None


def target_colors(palette, panel_rgb=None):
    """The RGB of every color name of the palette: the real panel colors (panel_rgb) first, the contract's ideal colors of [colors] otherwise."""
    ideal = contract.load()["colors"]
    out = []
    for name in palette:
        src = (panel_rgb or {}).get(name, ideal.get(name))
        if src is None:
            raise ImageConvError(T("cli.imageconv.err.unknown_color", name=repr(name)))
        out.append(_hex_rgb(src))
    return out


def _fit(im, w, h, fit, pad_rgb):
    im = im.convert("RGB")
    sw, sh = im.size
    if sw < 1 or sh < 1:
        raise ImageConvError(T("cli.imageconv.err.empty"))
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


# ---------------------------------------------------------------- 照片專用抖動（dither="photo"）
# 為什麼不直接用 fs：六色電子紙沒有灰色原色，Floyd–Steinberg 會用紅、綠、黃、藍的細點湊出中性灰，照片就又粗又灰。
# 做法三件事：(1) 先拉開對比與飽和度，(2) Atkinson 擴散（只擴散 6/8 的誤差，暗部與亮部不被誤差拖髒）＋蛇行掃描，
# (3) 最近色在 CIE Lab 裡挑，且色度（a、b）的差放大，讓中性色寧可選黑或白、不選彩色細點。
# 只用標準庫與 PIL（沒有 numpy）；結果完全由輸入決定。
PHOTO_AUTOCONTRAST_CUTOFF = 1     # 每端丟掉 1% 的極端像素再拉開直方圖
PHOTO_SATURATION = 1.8            # 墨水色域小，飽和度先拉高，彩色才不會被洗成灰
PHOTO_CONTRAST = 1.15
CHROMA_WEIGHT = 3.0               # Lab 距離 dL^2 + CHROMA_WEIGHT * (da^2 + db^2)：色度差的權重（經驗值，視覺比對挑的）
_KEY_SHIFT = 2                    # 快取鍵：每通道取 6 位元（256 -> 64 級），鍵的中心點代表那一格的顏色


def _photo_prep(im):
    im = ImageOps.autocontrast(im, cutoff=PHOTO_AUTOCONTRAST_CUTOFF)
    im = ImageEnhance.Color(im).enhance(PHOTO_SATURATION)
    return ImageEnhance.Contrast(im).enhance(PHOTO_CONTRAST)


def _lab(r, g, b):
    """sRGB（0–255）→ CIE Lab（D65）。"""
    def lin(c):
        c /= 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = lin(r), lin(g), lin(b)
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.9505
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.089

    def f(t):
        return t ** (1.0 / 3.0) if t > 0.008856 else 7.787 * t + 16.0 / 116.0
    fx, fy, fz = f(x), f(y), f(z)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def _photo_indices(im, rgb):
    """Atkinson + serpentine scan + nearest color in Lab. im is an RGB picture, rgb the palette's real colors; returns one index per pixel (row-major)."""
    w, h = im.size
    pal_lab = [_lab(*c) for c in rgb]
    cache = {}
    half = (1 << _KEY_SHIFT) // 2

    def nearest(r, g, b):
        key = ((r >> _KEY_SHIFT) << 16) | ((g >> _KEY_SHIFT) << 8) | (b >> _KEY_SHIFT)
        i = cache.get(key)
        if i is None:
            L, A, B = _lab(((r >> _KEY_SHIFT) << _KEY_SHIFT) + half, ((g >> _KEY_SHIFT) << _KEY_SHIFT) + half,
                           ((b >> _KEY_SHIFT) << _KEY_SHIFT) + half)
            best = None
            for n, (pl, pa, pb) in enumerate(pal_lab):
                d = (L - pl) ** 2 + CHROMA_WEIGHT * ((A - pa) ** 2 + (B - pb) ** 2)
                if best is None or d < best:
                    best, i = d, n
            cache[key] = i
        return i

    # 左右各補 2 欄、下面補 2 列接住擴散出去的誤差（那些格子不會被讀）
    stride = w + 4
    R = [0.0] * (stride * (h + 2))
    G = list(R)
    B = list(R)
    data = im.tobytes()
    for y in range(h):
        base = y * stride + 2
        row = data[y * w * 3:(y + 1) * w * 3]
        R[base:base + w] = map(float, row[0::3])
        G[base:base + w] = map(float, row[1::3])
        B[base:base + w] = map(float, row[2::3])
    out = bytearray(w * h)
    for y in range(h):
        if y % 2 == 0:
            xs, s = range(w), 1
        else:
            xs, s = range(w - 1, -1, -1), -1          # 蛇行：奇數列由右往左，擴散方向（dx）跟著鏡射
        base = y * stride + 2
        d1, d2 = stride - s, stride + s                # (-1,+1) 與 (+1,+1)
        for x in xs:
            i = base + x
            r, g, b = R[i], G[i], B[i]
            r = 0.0 if r < 0.0 else (255.0 if r > 255.0 else r)    # 擴散可能把值推出範圍：先夾住再算誤差
            g = 0.0 if g < 0.0 else (255.0 if g > 255.0 else g)
            b = 0.0 if b < 0.0 else (255.0 if b > 255.0 else b)
            k = nearest(int(r), int(g), int(b))
            out[y * w + x] = k
            tr, tg, tb = rgb[k]
            er, eg, eb = (r - tr) * 0.125, (g - tg) * 0.125, (b - tb) * 0.125
            if er == 0.0 and eg == 0.0 and eb == 0.0:
                continue
            # Atkinson：(+1,0) (+2,0) (-1,+1) (0,+1) (+1,+1) (0,+2) 各 1/8
            for j in (i + s, i + 2 * s, i + d1, i + stride, i + d2, i + 2 * stride):
                R[j] += er
                G[j] += eg
                B[j] += eb
    return bytes(out)


def to_indices(im, palette, panel_rgb=None, size=None, fit="cover", dither=DEFAULT_DITHER):
    """Returns (w, h, index bytes, one per pixel, row-major). size = (w, h); without it the size of the original."""
    if fit not in FITS:
        raise ImageConvError(T("cli.imageconv.err.fit", list=", ".join(FITS), text=repr(fit)))
    if dither not in DITHERS:
        raise ImageConvError(T("cli.imageconv.err.dither", list=", ".join(DITHERS), text=repr(dither)))
    bpp_for(len(palette))
    w, h = size if size else im.size
    if w < 1 or h < 1:
        raise ImageConvError(T("cli.imageconv.err.size", w=w, h=h))
    rgb = target_colors(palette, panel_rgb)
    pad = rgb[palette.index("white")] if "white" in palette else rgb[0]
    src = _fit(im, w, h, fit, pad)
    if dither == "photo":
        if all(max(c) - min(c) <= 16 for c in rgb):
            # 中性調色盤（只有黑白灰）：_photo_prep 的逐通道 autocontrast＋飽和度是為彩色墨水設計的，對
            # 中性目標會把中間調推成飽和極值（裁切後沒有純黑白的圖，灰被推成青），Lab 最近色加上 RGB
            # 誤差擴散夾住後整片剩純色（2026-12-20 Metalio 實機回報：方格有、內容純色）。改走亮度：只拉一點
            # 對比、不拉飽和度，Atkinson 在灰階上擴散，色階由黑白點密度呈現。
            gray = ImageEnhance.Contrast(src.convert("L")).enhance(PHOTO_CONTRAST)
            return w, h, _photo_indices(gray.convert("RGB"), rgb)
        return w, h, _photo_indices(_photo_prep(src), rgb)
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
    """One index per pixel -> packed (row-major, high bit on the left, every row padded to a byte)."""
    if bpp not in (1, 2, 4):
        raise ImageConvError(T("cli.imageconv.err.bpp"))
    if len(indices) != w * h:
        raise ImageConvError(T("cli.imageconv.err.pixels"))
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
    """The inverse of pack (for tests and previews)."""
    stride = (w * bpp + 7) // 8
    per, mask = 8 // bpp, (1 << bpp) - 1
    out = bytearray()
    for y in range(h):
        base = y * stride
        for x in range(w):
            out.append((bits[base + x // per] >> (8 - bpp * (x % per + 1))) & mask)
    return bytes(out)


def convert(im, palette, panel_rgb=None, size=None, fit="cover", dither=DEFAULT_DITHER, x=0, y=0):
    """Returns the image element of display.scene (a dict, bits is bytes)."""
    w, h, idx = to_indices(im, palette, panel_rgb, size, fit, dither)
    bpp = bpp_for(len(palette))
    return {"kind": "image", "x": x, "y": y, "w": w, "h": h, "bpp": bpp, "bits": pack(idx, w, h, bpp)}
