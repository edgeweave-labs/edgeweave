"""Parts a plugin adds to the workbench: the `workbench_part` extension point (plugins/extensions.py; docs/guides/write-a-plugin.md).

A part brings routes, and scripts and style sheets that the page loads after its own (/parts.json names them, /part/<plugin id>/<file> serves them). Its scripts
attach to the places the page keeps open (static/parts.js). Without a plugin there is no part, and the page shows nothing in those places."""
import mimetypes
from pathlib import Path


class Part:
    kind = ""
    label = ""
    origin = ""

    static = None                # the folder of the files below
    scripts = ()                 # file names in `static`, loaded in this order
    styles = ()
    routes = {}                  # {(method, pattern): kind}: every route `mount` adds, as in workbench/routes.py

    def mount(self, wb, get, post):
        """Add the routes: `@get(pattern)` / `@post(pattern)` on `async def handler(req, *groups)`, like workbench/server.py. `wb`: workbench.core.Workbench."""

    def mount_vibe(self, engine, get, post):
        """The same with the vibe engine (vibe.engine.Engine), when the workbench has one."""


def parts():
    from plugins import extensions
    extensions.load()
    return extensions.get("workbench_part")


def _plugin(part):
    return part.origin.partition(":")[2]


def listing():
    """What the page loads: {"scripts": [url], "styles": [url]}."""
    out = {"scripts": [], "styles": []}
    for part in parts():
        for key, names in (("scripts", part.scripts), ("styles", part.styles)):
            out[key] += ["/part/%s/%s" % (_plugin(part), n) for n in names]
    return out


def file(plugin_id, name):
    """(bytes, content type) of a file that a part names, else None: only those files are served, not the folder."""
    for part in parts():
        if _plugin(part) == plugin_id and part.static and name in (*part.scripts, *part.styles):
            return (Path(part.static) / name).read_bytes(), (mimetypes.guess_type(name)[0] or "application/octet-stream") + "; charset=utf-8"
    return None


def kind(method, pattern):
    """The kind of a route of a part, or None (plugins/offers.py)."""
    return next((p.routes[(method, pattern)] for p in parts() if (method, pattern) in p.routes), None)
