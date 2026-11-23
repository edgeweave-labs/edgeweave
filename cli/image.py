"""weave image：把一張照片轉成某個螢幕的 image 元素（SPEC-E1002 的 B2）。

螢幕的規格有三種來源（擇一）：--node（連到執行中的 Hub，讀能力池裡該節點的 display.scene spec）、--board（板子 id 或 .toml，不用開 Hub）、
--palette（直接給色名；可再用 --panel-rgb 給實拍色，--size 給尺寸）。輸出：場景 JSON（背景＋這一個 image 元素，bits 用 bits_b64，
可以直接給 `weave mock` 或貼進 app 的設計稿）和預覽 PNG（用實拍色畫，看起來就是面板上的樣子）。轉換的規則全在 cli/imageconv.py。
"""
import base64
import json
import sys
from pathlib import Path

from cli.lang import T

ROOT = Path(__file__).resolve().parent.parent


def add_parser(sub):
    p = sub.add_parser("image", help=T("cli.image.help"))
    p.add_argument("file", help=T("cli.image.file"))
    src = p.add_mutually_exclusive_group()
    src.add_argument("--node", metavar=T("cli.deploy.meta.device"), help=T("cli.image.node"))
    src.add_argument("--board", metavar=T("cli.image.meta_board"), help=T("cli.image.board"))
    src.add_argument("--palette", metavar=T("cli.image.meta_palette"), help=T("cli.image.palette"))
    p.add_argument("--panel-rgb", metavar="white=#f5f5f0,...", help=T("cli.image.panel_rgb"))
    p.add_argument("--cap", default=None, help=T("cli.image.cap"))
    p.add_argument("--size", metavar=T("cli.image.meta_size"), help=T("cli.image.size"))
    p.add_argument("--fit", choices=("cover", "contain"), default="cover", help=T("cli.image.fit"))
    p.add_argument("--dither", choices=("photo", "fs", "none"), default="photo",   # 要和 imageconv.DITHERS 一致（這裡不匯入，免得 --help 要載入 PIL）
                   help=T("cli.image.dither"))
    p.add_argument("-o", "--out", default=None, metavar=T("cli.image.meta_scene"), help=T("cli.image.out"))
    p.add_argument("--preview", default=None, metavar=T("cli.icon.meta_out"), help=T("cli.image.preview"))
    return p


def _parse_size(text):
    try:
        w, h = text.lower().split("x")
        w, h = int(w), int(h)
    except ValueError:
        raise ValueError("--size 要寫成 寬x高，例如 800x480（收到 %r）" % text) from None
    if w < 1 or h < 1:
        raise ValueError("--size 的寬高要是正數")
    return w, h


def _parse_panel(text):
    out = {}
    for part in (text or "").split(","):
        if part.strip():
            k, sep, v = part.partition("=")
            if not sep:
                raise ValueError("--panel-rgb 要寫成 色名=#rrggbb，逗號分隔（收到 %r）" % part)
            out[k.strip()] = v.strip()
    return out


def _screen_spec(caps, cap_id, where):
    import contract
    scr = [c for c in caps if c["kind"] == "display.scene" and cap_id in (None, c["id"])]
    if not scr:
        raise LookupError("%s 沒有螢幕%s" % (where, "（id＝%s）" % cap_id if cap_id else ""))
    if len(scr) > 1:
        raise LookupError("%s 有多個螢幕（%s），請用 --cap 指定" % (where, "、".join(c["id"] for c in scr)))
    cdef = contract.load()["capabilities"]["display.scene"]
    return contract.checker().fields(cdef["spec"], dict(scr[0].get("spec", {})), "spec")


def run(a, die, Report):
    import contract
    from PIL import Image, UnidentifiedImageError
    from cli import hubfile, imageconv
    rep = Report("image", a.json)
    spec = None
    try:
        if a.node:
            import asyncio
            from cli import main as m

            async def fn(c):
                n = m._find(c, a.node)
                return n["name"], n["caps"]
            try:
                name, caps = asyncio.run(m._with_tool(a, fn))
            except hubfile.NoHub as e:
                return die(str(e), a.json, 1)
            spec = _screen_spec(caps, a.cap, "節點 %s" % name)
        elif a.board:
            from sim.node import load_board
            b = load_board(a.board)
            spec = _screen_spec(b["capability"], a.cap, "板子 %s" % b["id"])
        if spec is not None:
            palette, panel, size = list(spec["palette"]), spec.get("panel_rgb"), (spec["width"], spec["height"])
        else:
            if not a.palette:
                return die("要用 --node、--board 或 --palette 其中一個說明螢幕", a.json, 2)
            palette, panel, size = [x.strip() for x in a.palette.split(",") if x.strip()], _parse_panel(a.panel_rgb), None
        if a.size:
            size = _parse_size(a.size)
        if size is None:
            return die("--palette 要同時給 --size（寬x高）", a.json, 2)
        with Image.open(a.file) as im:
            el = imageconv.convert(im, palette, panel, size, a.fit, a.dither)
    except (OSError, UnidentifiedImageError, ValueError, LookupError, FileNotFoundError, imageconv.ImageConvError) as e:
        return die("轉圖失敗：%s" % e, a.json, 1)

    if spec is not None:                                   # 有螢幕規格就用場景驗證器（和裝置同一份 C）驗一次，被拒絕要講
        from cli import main as m
        m.ensure_built("build/libweave_scene.so")
        from scene.binding import lib
        r, _ = lib().render(spec, {"background": "white" if "white" in palette else palette[0], "elements": [el]})
        if not r.ok:
            rep.fail("這張圖在這個螢幕上會被拒絕：%s" % r.message)
            rep.data.update(rejected={"element": r.element, "rule": r.code, "message": r.message})
            return rep.finish()
    out = Path(a.out) if a.out else ROOT / "out" / "image.json"
    prev = Path(a.preview) if a.preview else out.with_suffix(".preview.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    scene = {"background": "white" if "white" in palette else palette[0],
             "elements": [{"kind": "image", "x": el["x"], "y": el["y"], "w": el["w"], "h": el["h"], "bpp": el["bpp"],
                           "bits_b64": base64.b64encode(el["bits"]).decode()}]}
    out.write_text(json.dumps(scene), encoding="utf-8")
    rgb = imageconv.target_colors(palette, panel)
    idx = imageconv.unpack(el["bits"], el["w"], el["h"], el["bpp"])
    pim = Image.new("RGB", (el["w"], el["h"]))
    pim.putdata([rgb[v] for v in idx])
    prev.parent.mkdir(parents=True, exist_ok=True)
    pim.save(prev)
    used = sorted({palette[v] for v in set(idx)})
    rep.say(T("cli.image.done", w=el["w"], h=el["h"], bpp=el["bpp"], n=len(el["bits"]), fit=T("cli.image.fit_cover" if a.fit == "cover" else "cli.image.fit_contain"),
              dither={"photo": T("cli.image.dither_photo"), "fs": "Floyd–Steinberg", "none": T("cli.image.dither_none")}[a.dither], colors=T("cli.list_sep").join(used)))
    rep.say(T("cli.image.written", json=out, png=prev))
    rep.data.update(json=str(out), png=str(prev), w=el["w"], h=el["h"], bpp=el["bpp"], bytes=len(el["bits"]), colors=used)
    return rep.finish()
