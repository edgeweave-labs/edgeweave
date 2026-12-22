"""A scene file (JSON) as `weave mock` and `weave show` read it.

Besides the contract's Scene, an element may carry shortcuts that are turned into contract fields here: `bits_hex` or `bits_b64` (the bytes of a mask or
an image), or `raster_text` (with `px`, optional `max_width` and `right`) to have text rendered into a mask. The result still has to pass the contract's
Scene check (the caller does it).
"""
import base64
import json
from pathlib import Path


class SceneFileError(Exception):
    def __init__(self, code, **params):
        super().__init__(code)
        self.code, self.params = code, params


def load(path, width):
    """The scene in `path` with its shortcuts expanded. `width` is the screen's width (the default line width of raster_text)."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SceneFileError("read_fail", path=path, err=e) from None
    for el in raw.get("elements", []) if isinstance(raw, dict) else []:
        if not isinstance(el, dict):
            continue
        if "raster_text" in el:         # 設計稿的捷徑：{"kind":"mask","raster_text":"中文","px":16,"x":..,"y":..,"color":..}
            from hostnode.raster import RasterError, RasterText
            try:
                r = RasterText().render(el.pop("raster_text"), int(el.pop("px", 16)), int(el.pop("max_width", width)))
            except RasterError as e:
                raise SceneFileError("raster_fail", err=e) from None
            el.update(kind="mask", w=r["w"], h=r["h"], bits=r["bits"])
            if "right" in el:           # 靠右對齊：右緣的 x 座標
                el["x"] = el.pop("right") - r["w"]
        elif "bits_hex" in el:
            el["bits"] = bytes.fromhex(el.pop("bits_hex"))
        elif "bits_b64" in el:
            el["bits"] = base64.b64decode(el.pop("bits_b64"))
    return raw
