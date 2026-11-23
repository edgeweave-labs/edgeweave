"""The capability-provider registry. One table for everything: the core registers its own providers here with
`register(kind, cls)` and a plugin registers its providers through the `Registrar` it is handed, which only accepts
kinds in the plugin's namespace. There is no other way to make a node serve a capability kind."""
import importlib
import sys

CORE = "core"


class RegistryError(Exception):
    pass


_kinds = {}             # kind -> (provider class, origin)
_loaded_plugins = set()
_added_paths = []


def register(kind, cls, origin=CORE):
    """Register a provider class for a capability kind. Registering the same kind twice is an error."""
    if kind in _kinds:
        raise RegistryError("capability kind %r already has a provider (from %s)" % (kind, _kinds[kind][1]))
    _kinds[kind] = (cls, origin)
    return cls


def get(kind):
    ent = _kinds.get(kind)
    return ent[0] if ent else None


def origin(kind):
    ent = _kinds.get(kind)
    return ent[1] if ent else None


def kinds():
    return sorted(_kinds)


class Registrar:
    """What a plugin's `register(reg)` function receives: `reg.add(kind, cls)`."""

    def __init__(self, plugin_id, staged):
        self.plugin_id, self._staged = plugin_id, staged

    def add(self, kind, cls):
        if not kind.startswith(self.plugin_id + "."):
            raise RegistryError("plugin %r may only register kinds starting with %r (got %r)" % (self.plugin_id, self.plugin_id + ".", kind))
        if kind in _kinds or kind in self._staged:
            raise RegistryError("capability kind %r already has a provider" % kind)
        self._staged[kind] = cls
        return cls


def load_providers():
    """Import the provider modules of every discovered plugin (once). All-or-nothing per plugin: if any module
    fails to import or registers something it may not, nothing of that plugin is registered and PluginError is raised."""
    import plugins
    from plugins.loader import PluginError
    for plugin in plugins.discover().loaded:
        if plugin.id in _loaded_plugins:
            continue
        staged = {}
        added_paths = []
        try:
            for p in plugin.python_path:
                if str(p) not in sys.path:
                    sys.path.insert(0, str(p))
                    added_paths.append(str(p))
            for modname in plugin.provider_modules:
                mod = importlib.import_module(modname)
                fn = getattr(mod, "register", None)
                if fn is None:
                    raise RegistryError("module %s has no register(reg) function" % modname)
                fn(Registrar(plugin.id, staged))
            for kind in staged:
                if kind not in plugin.fragment["capabilities"]:
                    raise RegistryError("provider for %r, but the plugin's contract.toml does not define that kind" % kind)
        except Exception as e:  # noqa: BLE001
            for p in added_paths:
                if p in sys.path:
                    sys.path.remove(p)
            raise PluginError("plugin %r rejected: %s: %s" % (plugin.id, type(e).__name__, e)) from None
        for kind, cls in staged.items():
            _kinds[kind] = (cls, plugin.id)
        _loaded_plugins.add(plugin.id)
        _added_paths.extend(added_paths)


def reset_plugins():
    """Drop every provider that came from a plugin (tests / reconfiguration). Core registrations stay."""
    for kind in [k for k, (_, o) in _kinds.items() if o != CORE]:
        del _kinds[kind]
    _loaded_plugins.clear()
    for p in _added_paths:
        if p in sys.path:
            sys.path.remove(p)
    _added_paths.clear()
