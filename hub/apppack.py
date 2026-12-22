"""An app as a package the device can keep: the app's files plus `app.cbor`, its compiled manifest (runtime/app_manifest.py).

This is the platform half of "an app on the SD card or in the internal storage". The platform reads and validates `app.toml` (hub/apphost.py `load_app`, the one
loader), turns the icon into 288 bytes (tools/appicon.py) and writes the manifest; the device only reads the result (firmware/ew_system/appcat.c). The same
function builds the built-in system apps (tools/embed_sysapps.py) and the packages that `weave app pack` writes and the Hub pushes (hub/appinstall.py), so a
built-in app and an installed one cannot differ in what they are told.

A package holds `app.cbor`, `app.toml`, the icon, and every `.lua` file of the app (at most FILES_MAX files, PACKAGE_MAX bytes). Nothing else ships: not `.git`,
`tests`, `design`, `shots`, pictures other than the icon, and no file the app does not name.
"""
import tomllib
from pathlib import Path

from tools import appicon
from hub import msg
from hub.apphost import AppError, ContractTooOld, load_app
from runtime import app_manifest

MANIFEST = "app.cbor"
FILES_MAX = app_manifest.FILES_MAX
PACKAGE_MAX = app_manifest.PACKAGE_MAX


class PackError(Exception):
    pass


def load_app_dict(app_dir, lib=None, name=None):
    """The app dictionary of one app folder (what runtime/app_manifest.manifest and runtime/embed_apps.generate take). `lib`: {path: bytes} of Lua files that ship
    in every app (tools/embed_sysapps.py `_lib`; an app's own file of the same name wins). `name`: the id the app must have (default: the folder's name; the Hub's state folder keeps
    a version in a folder named after the version, so it says which app it is)."""
    sub = Path(app_dir)
    try:
        spec = load_app(sub)
    except ContractTooOld as e:
        raise PackError(str(e)) from None            # a sentence for the user as it is: nothing is wrong with the file, this platform is too old for the app
    except AppError as e:
        raise PackError("%s: %s" % (sub, e)) from None
    with open(sub / "app.toml", "rb") as f:
        raw = tomllib.load(f)
    if spec["id"] != (name or sub.name):
        raise PackError(msg.M("app.folder_name", path=sub, id=spec["id"]) if name is None else "%s: the id in app.toml (%s) is not the app's name (%s)" % (sub, spec["id"], name))
    icon = None
    if spec.get("icon"):
        try:
            icon = appicon.load(sub / spec["icon"])
        except appicon.IconError as e:
            raise PackError("%s: %s" % (sub, e)) from None
    files = dict(lib or {})
    for p in sorted(sub.rglob("*.lua")):
        if ".git" not in p.relative_to(sub).parts and "tests" not in p.relative_to(sub).parts[:1]:
            files[p.relative_to(sub).as_posix()] = p.read_bytes()
    name = raw.get("name", spec["id"])
    mark = raw.get("mark", name[:1])
    if not isinstance(name, str) or not isinstance(mark, str) or len(mark) != 1:
        raise PackError("%s: name must be text and mark one character" % sub)
    order = raw.get("order", 100)
    heap_kb = raw.get("heap_kb", 0)
    if isinstance(order, bool) or not isinstance(order, int) or isinstance(heap_kb, bool) or not isinstance(heap_kb, int) or heap_kb < 0:
        raise PackError("%s: order and heap_kb must be integers" % sub)
    return {"spec": spec, "name": name, "mark": mark, "order": order, "heap_kb": heap_kb, "files": files,
            "system": raw.get("system", True) is True, "hidden": raw.get("hidden", False) is True,
            "widget": spec.get("widget"), "icon": icon, "icon_path": spec.get("icon")}


def pack(app_dir, rev="", name=None):
    """The package of an app folder: {relative path: bytes} with `app.cbor` first. An installed app is never a system app: the manifest says so whatever app.toml says
    (the device ignores the flag for everything that does not come from the firmware image, and the manifest does not pretend)."""
    a = load_app_dict(app_dir, name=name)
    a["system"] = False
    sub = Path(app_dir)
    files = dict(a["files"])
    files["app.toml"] = (sub / "app.toml").read_bytes()
    if a["icon_path"]:
        files[a["icon_path"]] = (sub / a["icon_path"]).read_bytes()
    if "main.lua" not in files:
        raise PackError("%s: there is no main.lua" % sub)
    if len(files) + 1 > FILES_MAX:
        raise PackError("%s: %d files; a package holds at most %d (with the manifest)" % (sub, len(files) + 1, FILES_MAX))
    try:
        mf = app_manifest.manifest(a, files, rev)
    except app_manifest.ManifestError as e:
        raise PackError("%s: %s" % (sub, e)) from None
    if len(mf) + sum(len(d) for d in files.values()) > PACKAGE_MAX:
        raise PackError("%s: the package is larger than %d bytes" % (sub, PACKAGE_MAX))
    return {MANIFEST: mf, **dict(sorted(files.items()))}


def write(app_dir, dest, rev=""):
    """Write the package of `app_dir` into the folder `dest` (made if needed; `dest` is the app's own folder, `<sd>/apps/<id>`). Returns the file names written."""
    files = pack(app_dir, rev)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for p, data in files.items():
        t = dest / p
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_bytes(data)
    return list(files)
