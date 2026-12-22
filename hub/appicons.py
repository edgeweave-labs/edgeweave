"""The picture of an app for people who look at a list of apps, and how a list carries it.

A row of an app list says only which picture it is, `icon` = {"id": <16 hex digits of its content>, "color": bool} or None; whoever draws the list asks for the PNG once
(`hub.control` `app_icon`, the workbench's /api/icon/<id>.png). None = the app has no icon that can be used: it is shown with its character (`mark`).

`icon_color` of app.toml comes first. An app that has only `icon` is shown with exactly the 48 x 48 dots a device draws (tools/appicon.py), black on transparent.
"""
import hashlib
import threading
from collections import OrderedDict
from pathlib import Path

from tools import appicon

KEEP = 512                           # pictures kept in this process; one in use is put back in front every time a list is made
_lock = threading.Lock()             # a list of apps is made in a worker thread
_pngs = OrderedDict()                # id -> PNG bytes
_files = {}                          # (path, mtime_ns, size) -> PNG bytes or None: a file is read again only when it changed


def _read(path, make):
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        if key not in _files:
            if len(_files) >= KEEP:
                _files.clear()
            try:
                _files[key] = make(path)
            except appicon.IconError:
                _files[key] = None
        return _files[key]
    except OSError:
        return None


def describe(app_dir, raw):
    """The `icon` of a row. `raw`: a parsed app.toml, or what load_app made of it."""
    for key, make in (("icon_color", appicon.load_color), ("icon", appicon.load_png)):
        name = raw.get(key)
        if not appicon.inside(name):
            continue
        with _lock:
            png = _read(Path(app_dir) / name, make)
            if png is not None:
                k = hashlib.sha256(png).hexdigest()[:16]
                _pngs[k] = png
                _pngs.move_to_end(k)
                while len(_pngs) > KEEP:
                    _pngs.popitem(last=False)
                return {"id": k, "color": key == "icon_color"}
    return None


def png(key):
    """The PNG of an id this process has named in a list, or None."""
    return _pngs.get(key)
