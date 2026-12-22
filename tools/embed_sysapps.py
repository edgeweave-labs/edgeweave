#!/usr/bin/env python3
"""Build-time command: embed the device's system apps (firmware/sysapps/<id>/) and the contract catalogue into one C file (sysapps_table.c).

Usage: embed_sysapps.py OUT.c APPS_DIR [APPS_DIR...]
  An APPS_DIR that has an app.toml itself is one app (e.g. examples/metalio-brief); otherwise it has one sub-folder per app (app.toml + main.lua + other .lua). Sub-folders whose name starts with `_` are not apps:
  the .lua files in `_lib/` go into every app unchanged (next to the app's own files, so a `require` in the app finds them; no app uses it today, the UI kit is built into the runtime (weave.ui);
  on a name clash the app's own file wins).
  app.toml has the same fields as an app on the Hub and is checked with the same rules (hub/apphost.py load_app), plus a few optional
  fields for the system layer: name (display name), mark (one character on the icon), order (home list order, small first), heap_kb
  (Lua heap limit of this app, KB), hidden (true = not listed in sys.apps.list, e.g. the home app itself), system (default true; false =
  an ordinary app that may only change its own settings), [widget] (sizes, pass; read like load_widget in hub/apphost.py), [ui] chrome,
  [refresh] min_seconds / max_seconds (recorded only) and icon (a 48 x 48 black and white PNG next to app.toml; tools/appicon.py converts it
  to 288 bytes, the format of a mask element; none = the system draws a default icon).
  Declarative settings ([settings.<key>], rules in hub/settingsdecl.py) are embedded too.

This is the platform half: it reads and validates app.toml. The embedding format (the C text) is runtime/embed_apps.py, which does
not know the platform. The output is deterministic: the same input gives byte-identical output.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import sdk_path  # noqa: E402
sys.path.insert(1, str(sdk_path.SDK_ROOT / "runtime"))

sys.path.insert(2, str(ROOT / "tools"))

import contract  # noqa: E402
import plugins  # noqa: E402,F401  (the catalogue includes the plugins' capability kinds)
from hub import apppack, msg  # noqa: E402
from i18n import cli_lang  # noqa: E402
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
        if libdir.is_dir() and not (d / "app.toml").is_file():
            for p in sorted(libdir.rglob("*.lua")):
                lib[p.relative_to(libdir).as_posix()] = p.read_bytes()
        subs = [d] if (d / "app.toml").is_file() else sorted(d.iterdir())
        for sub in subs:
            if not sub.is_dir() or sub.name.startswith("_") or sub.name.startswith("."):
                continue
            try:
                a = apppack.load_app_dict(sub, lib)
            except apppack.PackError as e:
                raise EmbedError(str(e)) from None
            if a["spec"]["id"] in apps:
                raise EmbedError("app id %s 重複" % a["spec"]["id"])
            apps[a["spec"]["id"]] = a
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
    msg.use(cli_lang())           # the sentences of a refused app.toml, in the language of the person who builds (as cli/main.py does)
    sys.exit(main(sys.argv))
