"""weave icon：把 assets 裡的真圖（svg/png/jpg/webp）縮成 16x16 1-bit，印出 main.lua 能內嵌的一行
`<名稱> = "<64 hex>",`（16 列 x 每列 2 bytes，row-major、MSB-first）。只用標準函式庫＋Pillow。"""
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

from PIL import Image

from cli.lang import T

N = 16
SS = 8                    # SVG 超取樣倍率
BIG = N * SS


class IconError(Exception):
    pass


# ---------------------------------------------------------------- SVG

_NUM = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_ARGS = {"m": 2, "l": 2, "h": 1, "v": 1, "c": 6, "s": 4, "q": 4, "t": 2, "a": 7, "z": 0}


def _tokens(d):
    """產生 ('cmd', 字母) 或 ('num', 值)；弧線的 flag 要能黏在一起，所以由 parse_path 以位置驅動。"""
    return d


def _parse_path(d):
    """回傳多邊形清單（每個是 [(x, y), ...]，皆視為封閉）。"""
    polys, cur = [], []
    pos, n = 0, len(d)
    cmd = None
    x = y = sx = sy = 0.0
    lastc = None      # 上一個控制點（C/S 或 Q/T 用）
    lastk = None

    def skip():
        nonlocal pos
        while pos < n and d[pos] in " \t\r\n,":
            pos += 1

    def num():
        nonlocal pos
        skip()
        m = _NUM.match(d, pos)
        if not m:
            raise IconError("path 的數字讀不懂：%r" % d[pos:pos + 12])
        pos = m.end()
        return float(m.group())

    def flag():
        nonlocal pos
        skip()
        if pos < n and d[pos] in "01":
            pos += 1
            return d[pos - 1] == "1"
        raise IconError("path 的弧線旗標讀不懂")

    def flush():
        nonlocal cur
        if len(cur) >= 3:
            polys.append(cur)
        cur = []

    first = True
    while True:
        skip()
        if pos >= n:
            break
        ch = d[pos]
        if ch.isalpha():
            if ch.lower() not in _ARGS:
                raise IconError("path 有不認得的指令 %s" % ch)
            cmd = ch
            pos += 1
            if first and cmd not in "Mm":
                raise IconError("path 要從 M 開始")
            if cmd in "Zz":
                if cur:
                    x, y = sx, sy
                    flush()
                lastk = None
                continue
        elif cmd is None or cmd in "Zz":
            raise IconError("path 在 %r 附近不合法" % d[pos:pos + 12])
        elif cmd == "M":
            cmd = "L"           # 隱含的連續指令
        elif cmd == "m":
            cmd = "l"
        first = False
        rel = cmd.islower()
        c = cmd.lower()
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if c == "m":
            flush()
            x, y = ox + num(), oy + num()
            sx, sy = x, y
            cur = [(x, y)]
            lastk = None
        elif c == "l":
            x, y = ox + num(), oy + num()
            cur.append((x, y))
            lastk = None
        elif c == "h":
            x = (x if rel else 0.0) + num()
            cur.append((x, y))
            lastk = None
        elif c == "v":
            y = (y if rel else 0.0) + num()
            cur.append((x, y))
            lastk = None
        elif c in "cs":
            if c == "c":
                x1, y1 = ox + num(), oy + num()
            else:
                x1, y1 = (2 * x - lastc[0], 2 * y - lastc[1]) if lastk == "c" else (x, y)
            x2, y2 = ox + num(), oy + num()
            x3, y3 = ox + num(), oy + num()
            for i in range(1, 17):
                t = i / 16.0
                u = 1 - t
                cur.append((u ** 3 * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t ** 3 * x3,
                            u ** 3 * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t ** 3 * y3))
            lastc, lastk = (x2, y2), "c"
            x, y = x3, y3
        elif c in "qt":
            if c == "q":
                x1, y1 = ox + num(), oy + num()
            else:
                x1, y1 = (2 * x - lastc[0], 2 * y - lastc[1]) if lastk == "q" else (x, y)
            x2, y2 = ox + num(), oy + num()
            for i in range(1, 13):
                t = i / 12.0
                u = 1 - t
                cur.append((u * u * x + 2 * u * t * x1 + t * t * x2, u * u * y + 2 * u * t * y1 + t * t * y2))
            lastc, lastk = (x1, y1), "q"
            x, y = x2, y2
        elif c == "a":
            rx, ry, rot = num(), num(), num()
            fa, fs = flag(), flag()
            ex, ey = ox + num(), oy + num()
            cur.extend(_arc(x, y, rx, ry, rot, fa, fs, ex, ey))
            x, y = ex, ey
            lastk = None
    flush()
    return polys


def _arc(x1, y1, rx, ry, phi, fa, fs, x2, y2):
    if (x1, y1) == (x2, y2):
        return []
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0:
        return [(x2, y2)]
    p = math.radians(phi)
    cp, sp = math.cos(p), math.sin(p)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = x1p ** 2 / rx ** 2 + y1p ** 2 / ry ** 2
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s
    num = rx ** 2 * ry ** 2 - rx ** 2 * y1p ** 2 - ry ** 2 * x1p ** 2
    den = rx ** 2 * y1p ** 2 + ry ** 2 * x1p ** 2
    co = math.sqrt(max(0.0, num / den)) if den else 0.0
    if fa == fs:
        co = -co
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not fs and dt > 0:
        dt -= 2 * math.pi
    elif fs and dt < 0:
        dt += 2 * math.pi
    steps = max(8, int(abs(dt) / (math.pi / 32)) + 1)
    pts = []
    for i in range(1, steps + 1):
        t = t1 + dt * i / steps
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        pts.append((cp * ex - sp * ey + cx, sp * ex + cp * ey + cy))
    pts[-1] = (x2, y2)
    return pts


def _f(v, default=0.0):
    if v is None:
        return default
    m = _NUM.match(v.strip())
    return float(m.group()) if m else default


def _svg_polys(root):
    polys = []
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""
        if tag == "path":
            polys.extend(_parse_path(el.get("d") or ""))
        elif tag == "rect":
            x, y, w, h = _f(el.get("x")), _f(el.get("y")), _f(el.get("width")), _f(el.get("height"))
            if w > 0 and h > 0:
                polys.append([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        elif tag in ("circle", "ellipse"):
            cx, cy = _f(el.get("cx")), _f(el.get("cy"))
            rx = _f(el.get("r")) if tag == "circle" else _f(el.get("rx"))
            ry = rx if tag == "circle" else _f(el.get("ry"))
            if rx > 0 and ry > 0:
                polys.append([(cx + rx * math.cos(a * math.pi / 64), cy + ry * math.sin(a * math.pi / 64))
                              for a in range(128)])
        elif tag == "polygon":
            nums = [float(v) for v in _NUM.findall(el.get("points") or "")]
            pts = list(zip(nums[0::2], nums[1::2]))
            if len(pts) >= 3:
                polys.append(pts)
    return polys


def _fill(polys, tf):
    """偶奇規則掃描線填色，回傳 BIG*BIG 的 bytearray（1=有色）。"""
    sc, tx, ty = tf
    mask = bytearray(BIG * BIG)
    edges = []
    for poly in polys:
        pts = [(px * sc + tx, py * sc + ty) for px, py in poly]
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            if a[1] != b[1]:
                edges.append((a, b))
    for row in range(BIG):
        yc = row + 0.5
        xs = []
        for (ax, ay), (bx, by) in edges:
            if (ay <= yc < by) or (by <= yc < ay):
                xs.append(ax + (yc - ay) * (bx - ax) / (by - ay))
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            lo = max(0, int(math.ceil(xs[i] - 0.5)))
            hi = min(BIG, int(math.ceil(xs[i + 1] - 0.5)))
            if hi > lo:
                mask[row * BIG + lo:row * BIG + hi] = b"\x01" * (hi - lo)
    return mask


def _from_svg(path):
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as e:
        raise IconError("讀不懂這個 SVG：%s" % e)
    if not str(root.tag).rsplit("}", 1)[-1] == "svg":
        raise IconError("這不是 SVG（最外層不是 <svg>）")
    vb = re.findall(_NUM.pattern, root.get("viewBox") or "")
    if len(vb) == 4:
        vx, vy, vw, vh = (float(v) for v in vb)
    else:
        vx = vy = 0.0
        vw, vh = _f(root.get("width")), _f(root.get("height"))
    if vw <= 0 or vh <= 0:
        raise IconError("SVG 沒有 viewBox，也沒有 width／height")
    try:
        polys = _svg_polys(root)
    except IconError:
        raise
    except (ValueError, ZeroDivisionError) as e:
        raise IconError("SVG 的形狀讀不懂：%s" % e)
    if not polys:
        raise IconError("SVG 裡沒有可畫的 path／rect／circle／polygon")
    sc = BIG / max(vw, vh)
    tf = (sc, (BIG - vw * sc) / 2 - vx * sc, (BIG - vh * sc) / 2 - vy * sc)
    mask = _fill(polys, tf)
    grid = []
    for y in range(N):
        row = []
        for x in range(N):
            cnt = sum(sum(mask[(y * SS + j) * BIG + x * SS:(y * SS + j) * BIG + x * SS + SS]) for j in range(SS))
            row.append(1 if cnt * 2 >= SS * SS else 0)
        grid.append(row)
    orig = Image.new("L", (BIG, BIG), 255)
    orig.putdata([0 if v else 255 for v in mask])
    return grid, orig


# ---------------------------------------------------------------- 點陣圖

def _from_raster(path):
    try:
        with Image.open(path) as im:
            im.load()
            has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            im = im.convert("RGBA")
    except Exception as e:
        raise IconError("讀不懂這張圖：%s" % (e,))
    w, h = im.size
    s = N / max(w, h)
    nw, nh = max(1, round(w * s)), max(1, round(h * s))
    small = im.resize((nw, nh), Image.LANCZOS)
    ox, oy = (N - nw) // 2, (N - nh) // 2
    px = small.load()
    grid = [[0] * N for _ in range(N)]
    for y in range(nh):
        for x in range(nw):
            r, g, b, a = px[x, y]
            if has_alpha:
                ink = a >= 128
            else:
                ink = (0.299 * r + 0.587 * g + 0.114 * b) < 128
            grid[oy + y][ox + x] = 1 if ink else 0
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    return grid, bg.convert("L")


# ---------------------------------------------------------------- 輸出

def to_hex(grid):
    out = []
    for row in grid:
        v = 0
        for b in row:
            v = (v << 1) | b
        out.append("%04x" % v)
    return "".join(out)


def preview(grid, orig, out, scale=16):
    big = N * scale
    a = orig.resize((big, big), Image.LANCZOS) if orig.size[0] == orig.size[1] else orig.copy()
    if a.size != (big, big):
        k = big / max(a.size)
        a = a.resize((max(1, round(a.width * k)), max(1, round(a.height * k))), Image.LANCZOS)
        c = Image.new("L", (big, big), 255)
        c.paste(a, ((big - a.width) // 2, (big - a.height) // 2))
        a = c
    b = Image.new("L", (big, big), 255)
    b.putdata([0 if grid[(i // big) // scale][(i % big) // scale] else 255 for i in range(big * big)])
    canvas = Image.new("L", (big * 2 + 16, big), 200)
    canvas.paste(a, (0, 0))
    canvas.paste(b, (big + 16, 0))
    d = os.path.dirname(os.path.abspath(out))
    os.makedirs(d, exist_ok=True)
    canvas.save(out, "PNG")


def convert(path):
    if not os.path.isfile(path):
        raise IconError("找不到檔案：%s" % path)
    if path.lower().endswith(".svg"):
        return _from_svg(path)
    return _from_raster(path)


def add_parser(sub):
    p = sub.add_parser("icon", help=T("cli.icon.help"))
    p.add_argument("image", help=T("cli.icon.image"))
    p.add_argument("-o", "--out", default=None, metavar=T("cli.icon.meta_out"), help=T("cli.icon.out"))
    return p


def run(a):
    try:
        grid, orig = convert(a.image)
        if a.out:
            preview(grid, orig, a.out)
    except IconError as e:
        print(T("cli.icon.failed", err=e), file=sys.stderr)
        return 1
    except OSError as e:
        print(T("cli.icon.failed", err=e), file=sys.stderr)
        return 1
    name = os.path.splitext(os.path.basename(a.image))[0]
    print('%s = "%s",' % (name, to_hex(grid)))
    return 0
