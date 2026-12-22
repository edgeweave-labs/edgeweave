"""The extension-point registry: one way for a plugin to attach to the platform.

An **extension point** is a place where the platform asks "who else provides this?": the app sources (plugins/appsource.py), devices to try apps on (plugins/tryout.py), commands of `weave` (cli/command.py) and parts of the workbench's pages
(workbench/part.py). A point is defined here with `define(...)`.

A plugin declares what it offers in plugin.toml, one table per object, named `<plugin id>.<name>`:

    [extensions.app_source."acme.templates"]
    label = "Acme templates"                 # a name for people
    module = "acme_edgeweave.sources"        # imported when the point is first asked; its register_extensions(reg) adds the object

and the module adds the object with `reg.add("app_source", "acme.templates", obj)`. Only what plugin.toml declares is accepted, the object
must be an instance of the point's base class, and the platform fills in the point's attributes from the declaration (`attach`). Loading is
all-or-nothing per plugin: if its module fails, the plugin's extensions are skipped, the reason is printed once and `errors()` has it, so one
broken plugin does not stop the Hub from starting. `plugins.discover()` only reads plugin.toml (no plugin code runs); code is imported by `load()`.
"""
import importlib
import re
import sys

COMMAND_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}\Z")
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\.[a-z0-9][a-z0-9_-]{0,63}\Z")


class ExtensionError(Exception):
    pass


class Point:
    """`base`: the class an object must be an instance of. `keys`: the declaration keys besides `module` and `label` that plugin.toml may have.
    `check(decl)` validates and normalises a declaration (raise ValueError(text)); `attach(obj, id, decl, plugin_id)` fills in the object."""

    def __init__(self, name, base, keys=(), check=None, attach=None):
        self.name, self.base, self.keys = name, base, tuple(keys)
        self.check = check or (lambda decl: decl)
        self.attach = attach or (lambda obj, ext_id, decl, plugin_id: None)


_points = {}
_objects = {}       # point name -> {id: object}
_done = set()       # plugin ids whose extensions were loaded (or failed: not tried again)
_errors = {}        # plugin id -> why its extensions could not be loaded


def define(point):
    _points[point.name] = point
    return point


def points():
    return dict(_points)


def check_declarations(raw, plugin_id):
    """The `[extensions.<point>."<id>"]` tables of plugin.toml -> {point: {id: {"label", "module", ...}}}. Raises ExtensionError."""
    if not isinstance(raw, dict):
        raise ExtensionError("`extensions` must be tables named [extensions.<point>.\"<plugin id>.<name>\"]")
    out = {}
    for pname, items in raw.items():
        point = _points.get(pname)
        if point is None:
            raise ExtensionError("unknown extension point %r (this platform has: %s)" % (pname, ", ".join(sorted(_points))))
        if not isinstance(items, dict):
            raise ExtensionError("extensions.%s must hold tables named <plugin id>.<name>" % pname)
        for ext_id, d in items.items():
            if not ID_RE.match(ext_id) or not ext_id.startswith(plugin_id + "."):
                raise ExtensionError("%s %r must be named %r followed by a name (letters, digits, - and _)" % (pname, ext_id, plugin_id + "."))
            if not isinstance(d, dict) or set(d) - ({"module", "label"} | set(point.keys)):
                raise ExtensionError("%s %r: only %s are allowed" % (pname, ext_id, ", ".join(sorted({"module", "label"} | set(point.keys)))))
            if not isinstance(d.get("module"), str) or not d["module"].strip():
                raise ExtensionError("%s %r needs `module` (the Python module whose register_extensions(reg) adds it)" % (pname, ext_id))
            label = d.get("label", ext_id)
            if not isinstance(label, str) or not label.strip():
                raise ExtensionError("%s %r: `label` must be text" % (pname, ext_id))
            try:
                decl = point.check(dict(d, label=label))
            except ValueError as e:
                raise ExtensionError("%s %r: %s" % (pname, ext_id, e)) from None
            out.setdefault(pname, {})[ext_id] = decl
    return out


class Registrar:
    """What a plugin's `register_extensions(reg)` receives: `reg.add(point, id, obj)`, only for what plugin.toml declares."""

    def __init__(self, plugin, staged):
        self.plugin, self._staged = plugin, staged

    def add(self, point, ext_id, obj):
        decl = self.plugin.extensions.get(point, {}).get(ext_id)
        if decl is None:
            raise ExtensionError("plugin %r declares no %s %r in plugin.toml" % (self.plugin.id, point, ext_id))
        if not isinstance(obj, _points[point].base):
            raise ExtensionError("%s %r must be an instance of %s" % (point, ext_id, _points[point].base.__name__))
        if (point, ext_id) in self._staged:
            raise ExtensionError("%s %r was added twice" % (point, ext_id))
        self._staged[(point, ext_id)] = obj
        return obj


def load():
    """Import the modules of the plugins' extensions (once per plugin) and keep the objects they add, in plugin and plugin.toml order."""
    import plugins
    from plugins import registry
    for plugin in plugins.discover().loaded:
        if plugin.id in _done or not plugin.extensions:
            continue
        _done.add(plugin.id)
        staged, added_paths = {}, []
        try:
            for p in plugin.python_path:
                if str(p) not in sys.path:
                    sys.path.insert(0, str(p))
                    added_paths.append(str(p))
            decls = [(pn, i, d) for pn, items in plugin.extensions.items() for i, d in items.items()]
            for modname in dict.fromkeys(d["module"] for _, _, d in decls):
                fn = getattr(importlib.import_module(modname), "register_extensions", None)
                if fn is None:
                    raise ExtensionError("module %s has no register_extensions(reg) function" % modname)
                fn(Registrar(plugin, staged))
            missing = sorted("%s %s" % (pn, i) for pn, i, _ in decls if (pn, i) not in staged)
            if missing:
                raise ExtensionError("plugin.toml declares %s, but its module did not add it" % ", ".join(missing))
        except Exception as e:  # noqa: BLE001
            for p in added_paths:
                if p in sys.path:
                    sys.path.remove(p)
            _errors[plugin.id] = "%s: %s" % (type(e).__name__, e)
            print("plugin %r: extensions not loaded: %s" % (plugin.id, _errors[plugin.id]), file=sys.stderr, flush=True)
            continue
        for (pn, ext_id), obj in staged.items():
            _points[pn].attach(obj, ext_id, plugin.extensions[pn][ext_id], plugin.id)
            _objects.setdefault(pn, {})[ext_id] = obj
        registry._added_paths.extend(added_paths)          # taken off sys.path again by plugins.reset()


def get(point):
    """The objects the plugins added to `point` (call load() first), in plugin and plugin.toml order."""
    return list(_objects.get(point, {}).values())


def errors():
    return dict(_errors)


def reset():
    _objects.clear()
    _done.clear()
    _errors.clear()


# ---------------------------------------------------------------- the points

def _define_app_source():
    from plugins.appsource import TAG_OTHER, TAGS, AppSource

    def check(decl):
        decl.setdefault("tag", TAG_OTHER)
        if decl["tag"] not in TAGS:
            raise ValueError("`tag` must be one of %s" % ", ".join(TAGS))
        return decl

    def attach(src, ext_id, decl, plugin_id):                # the platform decides name, label, tag and origin, as plugin.toml says
        src.kind, src.label, src.tag, src.origin = ext_id, decl["label"], decl["tag"], "plugin:" + plugin_id

    define(Point("app_source", AppSource, keys=("tag",), check=check, attach=attach))


_define_app_source()


def _define_plain(name, base):
    """A point whose objects only get their name, label and origin from plugin.toml."""
    def attach(obj, ext_id, decl, plugin_id):
        obj.kind, obj.label, obj.origin = ext_id, decl["label"], "plugin:" + plugin_id

    define(Point(name, base, attach=attach))


def _define_try_out():
    from plugins.tryout import TryOut
    _define_plain("try_out", TryOut)


_define_try_out()


def _define_cli_command():
    from cli.command import Command

    def check(decl):
        if not isinstance(decl.get("command"), str) or not COMMAND_RE.match(decl["command"]):
            raise ValueError("`command` must be the word after `weave` (lowercase letters, digits and -)")
        return decl

    def attach(obj, ext_id, decl, plugin_id):
        obj.kind, obj.label, obj.origin, obj.command = ext_id, decl["label"], "plugin:" + plugin_id, decl["command"]

    define(Point("cli_command", Command, keys=("command",), check=check, attach=attach))


_define_cli_command()


def _define_workbench_part():
    from workbench.part import Part
    _define_plain("workbench_part", Part)


_define_workbench_part()
