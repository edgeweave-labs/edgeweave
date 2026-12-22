#!/usr/bin/env python3
"""App icons: `icon`, a 48 x 48, 1 bit picture packed into 288 bytes (what a device draws), and `icon_color`, a picture for the workbench.

The format is exactly the `bits` of a scene `mask` element: 48 rows of 6 bytes, the most significant bit is the leftmost pixel, 1 = ink (black).
The device does not decode anything: the bytes go straight into a `mask` element (`weave.ui` `app_icon`). The panel refreshes partially in 1 bit only, so there is no gray:
artwork may use dither patterns, but every pixel is black or white.

An app declares its icon in `app.toml` (`icon = "icon.png"`, a path inside the app folder). The packager (`runtime/embed_apps.py`, the same path for system apps and SD apps) calls
`load()` here. A PNG must be 48 x 48; transparent pixels count as white; a gray pixel is rounded to black or white at 50 percent. SVG needs `rsvg-convert` on the build machine
(there is no SVG decoder in the standard library or in Pillow), otherwise export a PNG.

`icon_color` is optional and never goes to a device: a small picture dithered to the few colours of an e-paper is unreadable, 1 bit is not. It is a square PNG of
COLOR_MIN to COLOR_MAX pixels a side and at most COLOR_BYTES.

  appicon.py convert ICON.png [--out FILE.bin] [--preview FILE.png]   print the size, optionally write the 288 bytes or a 1x preview
  appicon.py placeholder KIND --out ICON.png                          draw the placeholder art of the system apps (KIND: settings, about)
"""
import argparse
import io
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 48
ROW_BYTES = SIZE // 8
ICON_BYTES = ROW_BYTES * SIZE        # 288
COLOR_MIN, COLOR_MAX, COLOR_BYTES = 96, 256, 32 * 1024


class IconError(Exception):
    pass


def pack(img):
    """A 48 x 48 PIL image -> 288 bytes."""
    if img.size != (SIZE, SIZE):
        raise IconError("an app icon is %d x %d pixels, this one is %d x %d" % (SIZE, SIZE, img.width, img.height))
    rgba = img.convert("RGBA")
    flat = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    flat.alpha_composite(rgba)
    gray = flat.convert("L")
    out = bytearray()
    for y in range(SIZE):
        for bx in range(ROW_BYTES):
            b = 0
            for k in range(8):
                b = (b << 1) | (1 if gray.getpixel((bx * 8 + k, y)) < 128 else 0)
            out.append(b)
    return bytes(out)


def unpack(data):
    """288 bytes -> a 48 x 48 mode "1" image (black ink on white); the inverse of pack for tests and previews."""
    if len(data) != ICON_BYTES:
        raise IconError("an app icon is %d bytes, got %d" % (ICON_BYTES, len(data)))
    img = Image.new("1", (SIZE, SIZE), 1)
    for y in range(SIZE):
        for x in range(SIZE):
            if data[y * ROW_BYTES + x // 8] & (0x80 >> (x % 8)):
                img.putpixel((x, y), 0)
    return img


def _svg_to_png(path):
    exe = shutil.which("rsvg-convert")
    if exe is None:
        raise IconError("%s: SVG needs rsvg-convert on this machine; export a %d x %d PNG instead" % (path, SIZE, SIZE))
    with tempfile.TemporaryDirectory(prefix="appicon-") as d:
        out = Path(d) / "icon.png"
        r = subprocess.run([exe, "-w", str(SIZE), "-h", str(SIZE), "-o", str(out), str(path)], capture_output=True, text=True)
        if r.returncode != 0:
            raise IconError("%s: rsvg-convert failed: %s" % (path, r.stderr.strip()[:200]))
        with Image.open(out) as im:
            return im.convert("RGBA")


def load(path):
    """The icon file (PNG or SVG) -> 288 bytes. Raises IconError with a message that names the file."""
    path = Path(path)
    if not path.is_file():
        raise IconError("%s: no such icon file" % path)
    if path.suffix.lower() == ".svg":
        return pack(_svg_to_png(path))
    try:
        with Image.open(path) as im:
            im.load()
            return pack(im)
    except IconError as e:
        raise IconError("%s: %s" % (path, e)) from None
    except OSError as e:
        raise IconError("%s: not a readable image (%s)" % (path, e)) from None


def load_png(path):
    """The icon file as a PNG of exactly the dots a device draws: ink is black, paper is transparent."""
    ink = unpack(load(path)).convert("L").point(lambda v: 255 - v)
    img = Image.new("LA", (SIZE, SIZE), (0, 0))
    img.putalpha(ink)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def _png_size(path):
    """(width, height) of a PNG file. Only the head of the file is read; any other format is refused."""
    if path.suffix.lower() != ".png":
        raise IconError("%s: this has to be a PNG" % path.name)
    try:
        with Image.open(path, formats=["PNG"]) as im:
            return im.size
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise IconError("%s: not a readable PNG (%s)" % (path.name, e)) from None


def _color_ok(path):
    w, h = _png_size(path)
    if w != h or not COLOR_MIN <= w <= COLOR_MAX:
        raise IconError("%s: it is %d x %d pixels; it has to be square, %d to %d pixels a side" % (path.name, w, h, COLOR_MIN, COLOR_MAX))
    n = path.stat().st_size
    if n > COLOR_BYTES:
        raise IconError("%s: it is %d KB; at most %d KB" % (path.name, (n + 1023) // 1024, COLOR_BYTES // 1024))


def load_color(path):
    """The `icon_color` file as it is, checked. Raises IconError."""
    path = Path(path)
    if not path.is_file():
        raise IconError("%s: no such icon file" % path)
    _color_ok(path)
    try:
        with Image.open(path, formats=["PNG"]) as im:
            im.load()
    except (OSError, ValueError, SyntaxError) as e:
        raise IconError("%s: not a readable PNG (%s)" % (path.name, e)) from None
    return path.read_bytes()


def inside(name):
    """Is this a relative path that stays in the app's folder?"""
    return isinstance(name, str) and bool(name) and not Path(name).is_absolute() and ".." not in Path(name).parts


def check(key, path):
    """Does the file of `icon` or `icon_color` keep to the limits? Raises IconError. An SVG `icon` is only converted when a package is made."""
    path = Path(path)
    if key == "icon_color":
        _color_ok(path)
    elif path.suffix.lower() != ".svg":
        size = _png_size(path)
        if size != (SIZE, SIZE):
            raise IconError("%s: an app icon is %d x %d pixels, this one is %d x %d" % ((path.name, SIZE, SIZE) + size))


def placeholder(kind):
    """Placeholder art of the system apps: drawn to the same rules as a real icon (48 x 48, black and white, a 2 px rounded frame). The final icons come from the design canvas."""
    img = Image.new("1", (SIZE, SIZE), 1)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((1, 1, SIZE - 2, SIZE - 2), radius=9, outline=0, width=2)
    cx = cy = SIZE // 2
    if kind == "settings":                               # a gear: a ring with eight teeth
        for i in range(8):
            ang = i * 45
            tooth = Image.new("1", (SIZE, SIZE), 1)
            td = ImageDraw.Draw(tooth)
            td.rectangle((cx - 3, cy - 17, cx + 3, cy - 11), fill=0)
            img.paste(0, mask=tooth.rotate(ang, center=(cx, cy), fillcolor=1).point(lambda v: 255 if v == 0 else 0))
        d.ellipse((cx - 11, cy - 11, cx + 11, cy + 11), outline=0, width=5)
    elif kind == "about":                                # an "i" in a circle
        d.ellipse((cx - 15, cy - 15, cx + 15, cy + 15), outline=0, width=3)
        d.ellipse((cx - 2, cy - 9, cx + 2, cy - 5), fill=0)
        d.rectangle((cx - 2, cy - 1, cx + 2, cy + 9), fill=0)
    else:
        raise IconError("unknown placeholder %r (settings, about)" % kind)
    return img


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert")
    c.add_argument("icon")
    c.add_argument("--out")
    c.add_argument("--preview")
    p = sub.add_parser("placeholder")
    p.add_argument("kind")
    p.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "convert":
            data = load(a.icon)
            if a.out:
                Path(a.out).write_bytes(data)
            if a.preview:
                unpack(data).convert("L").save(a.preview)
            print("%s: %d bytes, %d ink pixels" % (a.icon, len(data), sum(bin(b).count("1") for b in data)))
        else:
            placeholder(a.kind).convert("L").save(a.out)
    except IconError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
