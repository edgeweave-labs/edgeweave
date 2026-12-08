"""Host rendering: draw a scene on the host and send it as image elements, for a screen that draws only images.

A small device (the AI Passport recovery node: an ESP32-C3 without PSRAM) cannot hold the 76 800-byte framebuffer the scene renderer needs. Its screen
declares that it draws images only: no font tiers, and a `max_image_bytes`. For such a screen the host draws the scene with the same C renderer the
simulator uses (scene/weave_scene.c), as if the screen had the full renderer (all font tiers, masks up to a full screen), and turns the result into image
element: the box around everything that is not the background, with the fewest bits per pixel that hold the palette indices used. The device
then pastes it onto its panel band by band.

The device keeps one frame of at most `max_image_bytes` in all (it has no room for more), so a scene whose drawn part needs more than that is refused here
with `too_big`, before anything is sent: draw less, or use fewer colors (one bit per pixel holds two colors).
"""
import contract
from scene.binding import lib

TIERS = ["small", "medium", "large"]


class HostRenderError(Exception):
    def __init__(self, code, **params):
        super().__init__(code)
        self.code, self.params = code, params


def image_only(spec):
    """A screen that draws only images: it declares no font tiers and a max_image_bytes."""
    return not spec.get("font_tiers") and bool(spec.get("max_image_bytes"))


def render_spec(spec):
    """The spec the host draws with: the screen's size and palette, the renderer's full abilities."""
    full = dict(spec)
    full["font_tiers"] = list(TIERS)
    full["max_elements"] = max(int(spec.get("max_elements") or 0), 40)
    full["max_mask_bytes"] = (spec["width"] + 7) // 8 * spec["height"]
    return full


def _bbox(fb, w, h, bg):
    rows = [y for y in range(h) if any(v != bg for v in fb[y * w:(y + 1) * w])]
    if not rows:
        return None
    y0, y1 = rows[0], rows[-1] + 1
    x0, x1 = w, 0
    for y in range(y0, y1):
        line = fb[y * w:(y + 1) * w]
        for x in range(w):
            if line[x] != bg:
                x0 = min(x0, x)
                break
        for x in range(w - 1, -1, -1):
            if line[x] != bg:
                x1 = max(x1, x + 1)
                break
    return x0, y0, x1 - x0, y1 - y0


def _pack(fb, w, box, bpp):
    x0, y0, bw, bh = box
    out = bytearray()
    for y in range(y0, y0 + bh):
        acc, nbits = 0, 0
        for x in range(x0, x0 + bw):
            acc = (acc << bpp) | fb[y * w + x]
            nbits += bpp
            if nbits == 8:
                out.append(acc)
                acc, nbits = 0, 0
        if nbits:
            out.append(acc << (8 - nbits))
    return bytes(out)


def to_images(spec, scene):
    """Draw `scene` (already checked against the contract's Scene) for the image-only screen `spec`.
    Returns (scene of at most one image element, framebuffer): the framebuffer is what the screen will show, one palette index per pixel."""
    w, h = spec["width"], spec["height"]
    res, fb = lib().render(render_spec(spec), scene)
    if not res.ok:
        raise HostRenderError("rejected", element=res.element, rule=res.code, message=res.message)
    fb = bytes(fb)
    bg = spec["palette"].index(scene["background"])
    box = _bbox(fb, w, h, bg)
    out = {"background": scene["background"], "elements": []}
    if box is None:
        return out, fb
    x0, y0, bw, bh = box
    top = max(fb[y * w + x] for y in range(y0, y0 + bh) for x in range(x0, x0 + bw))
    bpp = next(b for b in (1, 2, 4) if top < (1 << b))
    stride = (bw * bpp + 7) // 8
    limit = int(spec["max_image_bytes"])
    if stride * bh > limit:
        raise HostRenderError("too_big", need=stride * bh, limit=limit, w=bw, h=bh, bpp=bpp)
    out["elements"].append({"kind": "image", "x": x0, "y": y0, "w": bw, "h": bh, "bpp": bpp, "bits": _pack(fb, w, box, bpp)})
    return contract.checker().check("Scene", out), fb
