#!/usr/bin/env python3
"""Build-time command: embed the device's system apps (firmware/sysapps/<id>/) and the contract catalogue into one C file (sysapps_table.c).

Usage: embed_sysapps.py OUT.c APPS_DIR [APPS_DIR...]
  Each APPS_DIR has one sub-folder per app (app.toml + main.lua + other .lua). Sub-folders whose name starts with `_` are not apps:
  the .lua files in `_lib/` go into every app unchanged (next to the app's own files, so the app's require "sysui" finds them;
  on a name clash the app's own file wins).
  app.toml has the same fields as an app on the Hub and is checked with the same rules (hub/apphost.py load_app), plus a few optional
  fields for the system layer: name (display name), mark (one character on the icon), order (home list order, small first), heap_kb
  (Lua heap limit of this app, KB), hidden (true = not listed in sys.apps.list, e.g. the home app itself), system (default true; false =
  an ordinary app that may only change its own settings), [widget] (sizes, pass; read like load_widget in hub/apphost.py).
  Declarative settings ([settings.<key>], rules in hub/settingsdecl.py) are embedded too.

This is the platform half: it reads and validates app.toml. The embedding format (the C text) is runtime/embed_apps.py, which does
not know the platform. The output is deterministic: the same input gives byte-identical output.
"""
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "runtime"))

import contract  # noqa: E402
import plugins  # noqa: E402,F401  (the catalogue includes the plugins' capability kinds)
from hub.apphost import AppError, load_app  # noqa: E402
import embed_apps  # noqa: E402  (runtime/embed_apps.py: the embedding format)
from embed_apps import EmbedError  # noqa: E402

LIB_DIR = "_lib"


def load_apps(dirs):
    apps = {}
    for d in dirs:
        d = Path(d)
        if not d.is_dir():
            continue
        lib = {}
        libdir = d / LIB_DIR
        if libdir.is_dir():
            for p in sorted(libdir.rglob("*.lua")):
                lib[p.relative_to(libdir).as_posix()] = p.read_bytes()
        for sub in sorted(d.iterdir()):
            if not sub.is_dir() or sub.name.startswith("_") or sub.name.startswith("."):
                continue
            try:
                spec = load_app(sub)
            except AppError as e:
                raise EmbedError("%s：%s" % (sub, e)) from None
            with open(sub / "app.toml", "rb") as f:
                raw = tomllib.load(f)
            if spec["id"] != sub.name:
                raise EmbedError("%s：app.toml 的 id（%s）要和目錄名稱一樣" % (sub, spec["id"]))
            if spec["id"] in apps:
                raise EmbedError("app id %s 重複" % spec["id"])
            files = dict(lib)
            for p in sorted(sub.rglob("*.lua")):
                files[p.relative_to(sub).as_posix()] = p.read_bytes()
            name = raw.get("name", spec["id"])
            mark = raw.get("mark", name[:1])
            if not isinstance(name, str) or not isinstance(mark, str) or len(mark) != 1:
                raise EmbedError("%s：name 要是文字、mark 要是一個字" % sub)
            order = raw.get("order", 100)
            heap_kb = raw.get("heap_kb", 0)
            if isinstance(order, bool) or not isinstance(order, int) or isinstance(heap_kb, bool) or not isinstance(heap_kb, int) or heap_kb < 0:
                raise EmbedError("%s：order、heap_kb 要是整數" % sub)
            apps[spec["id"]] = {"spec": spec, "name": name, "mark": mark, "order": order, "heap_kb": heap_kb, "files": files,
                                "system": raw.get("system", True) is True, "hidden": raw.get("hidden", False) is True,
                                "widget": spec.get("widget")}
    return apps


def generate(dirs):
    return embed_apps.generate(load_apps(dirs), contract.load())


def main(argv):
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        text = generate(argv[2:])
    except EmbedError as e:
        print("錯誤：%s" % e, file=sys.stderr)
        return 1
    Path(argv[1]).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
