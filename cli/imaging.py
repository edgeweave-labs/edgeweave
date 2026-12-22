"""framebuffer（palette 索引）→ PNG。顏色對照在契約的 [colors]。"""
import hashlib
from pathlib import Path

from PIL import Image

import contract
from cli.lang import T


def to_image(width, height, palette, pixels):
    colors = contract.load()["colors"]
    rgb = []
    for name in palette:
        h = colors[name]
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


def sha256(b):
    return hashlib.sha256(bytes(b)).hexdigest()


def colors_used(palette, pixels):
    return sorted({palette[v] for v in set(pixels)})
