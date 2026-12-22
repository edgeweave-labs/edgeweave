"""被拒絕的場景 → 輪廓圖（標出出錯的元素）和白話的元素清單。

畫法在渲染器（scene/weave_scene.c 的 weave_render_outline）；這裡只負責上色、放大、貼編號和整理清單。
"""
import io

from PIL import Image, ImageDraw, ImageFont

import i18n
from scene import binding
from scene.binding import lib
from workbench import labels

# Light, like paper: what was going to be drawn stays readable (dark on light, 4.5:1 or more, tests/test_workbench.py) in the light and the dark theme.
COLORS = {
    binding.OUTLINE_OUTSIDE: (201, 204, 210),
    binding.OUTLINE_SCREEN: (246, 246, 243),
    binding.OUTLINE_SCREEN_EDGE: (96, 101, 110),
    binding.OUTLINE_GHOST: (74, 79, 88),
    binding.OUTLINE_OK: (140, 146, 156),
    binding.OUTLINE_BAD: (201, 42, 24),
}
TAG_OK, TAG_INK = (74, 79, 88), (255, 255, 255)
BAD_RGB = COLORS[binding.OUTLINE_BAD]
MAX_MARGIN = 400
MIN_MARGIN = 10


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:          # 很舊的 Pillow
        return ImageFont.load_default()


def revive_bits(scene):
    """trace 裡的遮罩資料只剩長度（{"bytes": n}）。輪廓圖只需要長度對得上，內容用空白補。"""
    out = {"background": scene.get("background"), "elements": []}
    for e in scene.get("elements", []):
        e = dict(e)
        b = e.get("bits")
        if isinstance(b, dict) and "bytes" in b:
            e["bits"] = bytes(int(b["bytes"]))
        out["elements"].append(e)
    return out


def describe(spec, scene, lang=i18n.DEFAULT):
    """回傳 (圖的 PNG bytes, 資訊 dict)。scene 的 bits 要是 bytes（或 {"bytes": n}）。文字用 lang 寫（原因不隨語言的圖是同一張）。"""
    scene = revive_bits(scene)
    L = lib()
    boxes = L.element_boxes(spec, scene)
    W, H = spec["width"], spec["height"]
    over = MIN_MARGIN
    for b in boxes:
        if b["has_box"]:
            over = max(over, -b["x"], -b["y"], b["x"] + b["w"] - W, b["y"] + b["h"] - H)
    margin = min(over + 4, MAX_MARGIN)
    w, h, data = L.render_outline(spec, scene, margin)
    k = max(1, min(8, 640 // max(w, h)))
    im = Image.new("RGB", (w, h))
    im.putdata([COLORS[v] for v in data])
    if k > 1:
        im = im.resize((w * k, h * k), Image.NEAREST)
    d = ImageDraw.Draw(im)
    font = _font(max(14, min(24, 6 + k * 4)))
    elements = []
    for b in boxes:
        e = scene["elements"][b["index"]]
        rec = {"n": b["index"] + 1, "kind": b["kind"], "kind_label": i18n.text(labels.element_tr(b["kind"]), lang),
               "ok": b["ok"], "code": b["code"], "reason": "" if b["ok"] else i18n.text(labels.rule_of(b["code"], scene, spec, b["index"]), lang),
               "box": [b["x"], b["y"], b["w"], b["h"]] if b["has_box"] else None,
               "outside": bool(b["has_box"] and (b["x"] < 0 or b["y"] < 0 or b["x"] + b["w"] > W or b["y"] + b["h"] > H)),
               "text": e.get("text") if e.get("kind") == "text" else None}
        elements.append(rec)
        if not b["has_box"]:
            continue
        x = (b["x"] + margin) * k
        y = (b["y"] + margin) * k
        label = str(b["index"] + 1)
        tw = d.textlength(label, font=font)
        th = getattr(font, "size", 12)
        lx = max(0, min(x, im.width - tw - 8))
        ly = max(0, y - th - 6)
        if ly < 2:
            ly = min(im.height - th - 6, y + 2)
        d.rectangle([lx, ly, lx + tw + 8, ly + th + 4], fill=BAD_RGB if not b["ok"] else TAG_OK)
        d.text((lx + 4, ly + 1), label, fill=TAG_INK, font=font)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    bad = [r for r in elements if not r["ok"]]
    info = {"width": W, "height": H, "margin": margin, "scale": k, "elements": elements,
            "first_bad": bad[0]["n"] if bad else None, "bad_count": len(bad)}
    return buf.getvalue(), info
