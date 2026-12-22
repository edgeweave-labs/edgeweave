"""The test screen: one small scene that fits any screen, used to check that a device (or a model's simulated board) really shows
what it is told to. Used by `weave device add`, the workbench's add-a-device guide and the model research check.

Text in a scene is plain ASCII, so the same screen works for every language; the words around it (what to do) come from the catalogs.
`build(spec, name)` returns a scene the renderer of this screen accepts, or None when even the smallest layout does not fit. `frame=False` leaves out the
outline around the screen: a screen that draws only images gets the test screen drawn on the host (hub/hostrender.py), and only the drawn part is sent.
"""
import re

import contract
from scene.binding import lib

TIERS = ("large", "medium", "small")


def _ascii(text, limit):
    t = re.sub(r"[^\x20-\x7e]", "?", str(text or "")).strip()
    return t[:limit]


def _colors(spec):
    pal = list(spec["palette"])
    bg = "white" if "white" in pal else pal[0]
    ink = "black" if "black" in pal and bg != "black" else next((c for c in pal if c != bg), pal[0])
    accent = next((c for c in ("red", "blue", "green") if c in pal and c not in (bg, ink)), ink)
    return bg, ink, accent


def _scene(spec, name, title_tier, line_tier, frame=True):
    w, h = spec["width"], spec["height"]
    bg, ink, accent = _colors(spec)
    pad = 3 if min(w, h) < 100 else (6 if min(w, h) < 300 else 12)
    els = [{"kind": "rect", "x": 0, "y": 0, "w": w, "h": h, "color": accent, "filled": False}] if frame else []
    els.append({"kind": "text", "x": pad + 2, "y": pad + 2, "color": ink, "text": "EdgeWeave", "tier": title_tier})
    step = {"large": 46, "medium": 28, "small": 14}
    y = pad + 2 + step[title_tier] + (4 if title_tier != "small" else 2)
    if name:
        els.append({"kind": "text", "x": pad + 2, "y": y, "color": ink, "text": _ascii(name, 24), "tier": line_tier})
        y += step[line_tier]
    els.append({"kind": "text", "x": pad + 2, "y": y, "color": accent, "text": "Press a button", "tier": line_tier})
    return {"background": bg, "elements": els}


def build(spec, name="", frame=True):
    """A scene for this screen spec (the checked fields of display.scene), or None when nothing fits."""
    tiers = [t for t in TIERS if t in spec.get("font_tiers", TIERS)]
    for title in tiers:
        for line in tiers[tiers.index(title):]:
            for nm in (name, ""):
                scene = contract.checker().check("Scene", _scene(spec, nm, title, line, frame))
                r, _ = lib().render(spec, scene)
                if r.ok:
                    return scene
    return None
