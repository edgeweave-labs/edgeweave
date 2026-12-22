"""Host rendering: draw a scene on the host and send it as image elements, for a screen that draws only images.

A small device (the AI Passport recovery node: an ESP32-C3 without PSRAM) cannot hold the 76 800-byte framebuffer the scene renderer needs. Its screen
declares that it draws images only: no font tiers, and a `max_image_bytes`. For such a screen the host draws the scene with the same C renderer the
simulator uses (scene/weave_scene.c), as if the screen had the full renderer (all font tiers, masks up to a full screen), and turns the result into image
elements: the box around everything that is not the background, with the fewest bits per pixel that hold the palette indices used; when that is over
the screen's budget, the box in strips of rows, each with the bits it needs. The device then pastes them onto its panel band by band.

The device keeps one frame of at most `max_image_bytes` in all (it has no room for more), so a scene whose drawn part needs more than that is refused here
with `too_big`, before anything is sent: draw less, or use fewer colors (one bit per pixel holds two colors).

Two callers: `weave show` and the test screen of `weave device add` draw before they send; the Hub draws for apps (hub/hub.py), which see such a screen
with the abilities of the renderer (hub/directory.py) and do not know who draws.
"""
import contract
from hub import msg
from scene.binding import lib

TIERS = ["small", "medium", "large"]


class HostRenderError(Exception):
    def __init__(self, code, **params):
        super().__init__(code)
        self.code, self.params = code, params

    def reason(self):
        """The refusal in the words a screen uses for a picture it does not take: the rule, then the numbers."""
        if self.code == "rejected":
            return self.params["message"]
        return "too_big: " + msg.M("hostrender.too_big", **self.params)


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
    """The box (x, y, w, h) around every pixel that is not the background; None when there is none."""
    bg, x0, x1, y0, y1 = bytes([bg]), w, 0, None, 0
    for y in range(h):
        line = fb[y * w:(y + 1) * w]
        right = len(line.rstrip(bg))
        if right:
            y0, y1 = y if y0 is None else y0, y + 1
            x0, x1 = min(x0, w - len(line.lstrip(bg))), max(x1, right)
    return None if y0 is None else (x0, y0, x1 - x0, y1 - y0)


DIGITS = bytes.maketrans(bytes(range(16)), b"0123456789abcdef")


def _pack(fb, w, box, bpp):
    """The pixels of the box, `bpp` bits each, most significant first, every row padded to a whole byte (a row is read as one number in base 2, 4 or 16)."""
    x0, y0, bw, bh = box
    stride = (bw * bpp + 7) // 8
    pad = stride * 8 - bw * bpp
    return b"".join((int(fb[y * w + x0:y * w + x0 + bw].translate(DIGITS), 1 << bpp) << pad).to_bytes(stride, "big") for y in range(y0, y0 + bh))


def _depth(fb, w, box):
    """The fewest bits per pixel that hold every palette index inside the box."""
    x0, y0, bw, bh = box
    top = max(max(fb[y * w + x0:y * w + x0 + bw]) for y in range(y0, y0 + bh))
    return next(b for b in (1, 2, 4) if top < (1 << b))


def _size(box, bpp):
    return (box[2] * bpp + 7) // 8 * box[3]


def _join(a, b):
    """The part that covers two parts, `b` below `a`."""
    (ax, ay, aw, _), abpp = a
    (bx, by, bw, bh), bbpp = b
    x0, x1 = min(ax, bx), max(ax + aw, bx + bw)
    return (x0, ay, x1 - x0, by + bh - ay), max(abpp, bbpp)


def _strips(fb, w, box, bg, most):
    """The box cut into at most `most` strips of rows, each with its own box and bits per pixel, small in all: a thin colored line then no longer
    makes the black text around it cost two or four bits per pixel. Every drawn row starts as a strip; the two neighbors that cost least to join are
    joined until there are few enough and no free join is left."""
    parts = []
    for y in range(box[1], box[1] + box[3]):
        b = _bbox(fb[y * w:(y + 1) * w], w, 1, bg)
        if b is not None:
            b = (b[0], y, b[2], 1)
            parts.append((b, _depth(fb, w, b)))
    extra = [_size(*_join(a, b)) - _size(*a) - _size(*b) for a, b in zip(parts, parts[1:])]
    while extra and (len(parts) > most or min(extra) <= 0):
        i = extra.index(min(extra))
        parts[i:i + 2] = [_join(parts[i], parts[i + 1])]
        del extra[i]
        for k in (i - 1, i):
            if 0 <= k < len(extra):
                extra[k] = _size(*_join(parts[k], parts[k + 1])) - _size(*parts[k]) - _size(*parts[k + 1])
    return parts


def draws_itself(spec, scene):
    """True when the image-only screen can show the scene as it is: only images, together within its one frame, and nothing the renderer refuses."""
    els = scene["elements"]
    return (all(e["kind"] == "image" for e in els) and sum(len(e["bits"]) for e in els) <= int(spec["max_image_bytes"])
            and lib().render(spec, scene)[0].ok)


def to_images(spec, scene):
    """Draw `scene` (already checked against the contract's Scene) for the image-only screen `spec`.
    Returns (scene of image elements only, framebuffer): the framebuffer is what the screen will show, one palette index per pixel."""
    w, h = spec["width"], spec["height"]
    res, fb = lib().render(render_spec(spec), scene)
    if not res.ok:
        raise HostRenderError("rejected", element=res.element, rule=res.code, message=res.message)
    fb = bytes(fb)
    bg = spec["palette"].index(scene["background"])
    box = _bbox(fb, w, h, bg)
    limit = int(spec["max_image_bytes"])
    out = {"background": scene["background"], "elements": []}
    if box is None:
        return out, fb
    parts = [(box, _depth(fb, w, box))]
    if _size(*parts[0]) > limit:
        parts = _strips(fb, w, box, bg, int(spec.get("max_elements") or 1))
    need = sum(_size(*p) for p in parts)
    if need > limit:
        raise HostRenderError("too_big", need=need, limit=limit, w=box[2], h=box[3])
    for b, bpp in parts:
        out["elements"].append({"kind": "image", "x": b[0], "y": b[1], "w": b[2], "h": b[3], "bpp": bpp, "bits": _pack(fb, w, b, bpp)})
    return contract.checker().check("Scene", out), fb
