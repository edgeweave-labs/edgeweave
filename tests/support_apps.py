"""Small device apps for the tests of app storage and installation: an app folder written to a temporary directory, packed the way the Hub packs it (hub/apppack.py)."""
from pathlib import Path

from hub import apppack

TOML = '''id = "%(id)s"
name = "%(name)s"
mark = "%(mark)s"
version = "%(version)s"
summary = "a test app"

[ui]
chrome = "fullscreen"

[needs.screen]
kind  = "display.scene"
count = "one"

[needs.text]
kind  = "raster.text"
count = "one"

[needs.app]
kind  = "sys.app"
count = "one"
'''

LUA = '''local weave = require "weave"
local util = require "util"
local screen, text, app = weave.need("screen"), weave.need("text"), weave.need("app")
local info = app:get()
local r = text:render(util.label, 28, 400)
screen:show({ background = "white", elements = {
  { kind = "mask", x = 20, y = 140, w = r.w, h = r.h, color = "black", bits = r.bits } } })
weave.log("hello " .. weave.app_id .. " v" .. tostring(info.version) .. " from " .. tostring(info.store) .. " " .. util.label)
'''


def make_app(root, app_id, version="1.0", label="HELLO", name=None, mark="T", toml_extra="", lua=None):
    """An app folder `root/<app_id>/` with app.toml, main.lua and util.lua (a module the app requires). Returns the folder."""
    d = Path(root) / app_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "app.toml").write_text(TOML % {"id": app_id, "name": name or app_id, "mark": mark, "version": version} + toml_extra, encoding="utf-8")
    (d / "main.lua").write_text(lua or LUA, encoding="utf-8")
    (d / "util.lua").write_text('return { label = "%s" }\n' % label, encoding="utf-8")
    return d


def place(store_dir, app_dir, rev="", name=None):
    """Put the package of `app_dir` into `<store_dir>/apps/<name or app id>/` (what `weave app pack` does)."""
    dest = Path(store_dir) / "apps" / (name or Path(app_dir).name)
    apppack.write(app_dir, dest, rev)
    return dest


def push(host, files, app_id, rev="", target="sd", perms=None, chunk=3000, tamper=None, listed=None):
    """Drive a push the way the Hub does (hub/appinstall.py): begin, chunks, commit, then let the device's ui task run and read the status. Returns (begin reply, commit reply or None, status).
    `tamper(offset, data)` may change a chunk on the way (a damaged transfer); `listed` replaces the file list sent in begin (a lying sender)."""
    from runtime import app_manifest
    order = list(files)
    listing = listed if listed is not None else [{"p": p, "n": len(files[p]), "h": app_manifest.sha256_hex(files[p])} for p in order]
    args = {"id": app_id, "rev": rev, "target": target, "files": listing}
    if perms:
        args["perms"] = perms
    b = host.install_call("begin", args)
    if not b["ok"]:
        return b, None, host.install_call("status")
    stream = b"".join(files[p] for p in order)
    off = 0
    while off < len(stream):
        data = stream[off:off + chunk]
        if tamper is not None:
            data = tamper(off, data)
        r = host.install_call("chunk", {"offset": off, "data": data})
        if not r["ok"]:
            return b, r, host.install_call("status")
        off += len(data)
    c = host.install_call("commit")
    host.step(10)
    return b, c, host.install_call("status")
