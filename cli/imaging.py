"""framebuffer（palette 索引）→ PNG。顏色對照在契約的 [colors]。"""
import hashlib
import io
from pathlib import Path

from PIL import Image

import contract
from cli.lang import T


def to_image(width, height, palette, pixels):
    """The picture of a screen. ValueError when it is none (a device says what it likes): no size, a colour nobody knows, another number of pixels, a pixel that is not in the palette."""
    colors = contract.load()["colors"]
    if width < 1 or height < 1:
        raise ValueError(T("cli.device.img.size"))
    rgb = []
    for name in palette:
        h = colors.get(name)
        if h is None:
            raise ValueError(T("cli.device.img.color", name=name))
        rgb.append((int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)))
    if len(pixels) != width * height:
        raise ValueError(T("cli.device.img.count"))
    if pixels and max(pixels) >= len(palette):
        raise ValueError(T("cli.device.img.palette"))
    im = Image.new("RGB", (width, height))
    im.putdata([rgb[v] for v in pixels])
    return im


def save_png(path, width, height, palette, pixels):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    to_image(width, height, palette, pixels).save(path)
    return str(path)


def png_bytes(width, height, palette, pixels):
    out = io.BytesIO()
    to_image(width, height, palette, pixels).save(out, "PNG")
    return out.getvalue()


def sha256(b):
    return hashlib.sha256(bytes(b)).hexdigest()


def colors_used(palette, pixels):
    return sorted({palette[v] for v in set(pixels)})
