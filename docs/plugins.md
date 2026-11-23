# Plugins

A plugin adds capability kinds, providers, boards and apps to EdgeWeave without touching the platform repository.
The platform never imports a plugin by name: it reads a list, validates every plugin as a whole, and lets the plugin register
what it provides through the same registries the platform uses for its own capabilities.

Everything a plugin adds is namespaced. A plugin cannot override anything the platform defines; when a name clashes the plugin is
refused (all of it, not half of it) and the reason is printed.

## Layout

```
<plugin>/
  plugin.toml     id, name, version, the contract version it was written for, provider modules
  contract.toml   capability kinds, types and enums the plugin adds (optional)
  <package>/      Python package with the providers (any name; listed in plugin.toml)
  boards/         board or service-node descriptions (optional)
  apps/           apps (optional)
  config/         configuration examples (optional)
```

`plugin.toml`:

```toml
id = "acme"                         # namespace: lowercase letters, digits, underscore
name = "Acme extras"
version = "0.1.0"
requires_contract = 0               # must equal the platform's contract_version, otherwise the plugin is refused
providers = ["acme_edgeweave.providers"]   # modules imported when a node is built; each has register(reg)
# python_path = ["."]               # folders (relative to the plugin) added to sys.path; default: the plugin folder itself
```

## Loading

The list of plugins comes from `~/.config/edgeweave/edgeweave.toml`:

```toml
plugins   = ["~/src/acme-edgeweave"]
workspace = "~/.local/share/edgeweave/apps"   # where your own apps live (a folder named `apps`)
```

or from the environment variable `EDGEWEAVE_PLUGINS` (paths separated by `:`; it replaces the file's list, an empty value means no plugin).
`weave plugins` shows what is loaded, what was refused and why, and where apps come from. With no plugin configured the platform runs completely.

## Rules

1. **Namespace.** A capability kind starts with `<id>.` (`acme.thermostat`); a type or enum name starts with the CamelCase id (`AcmeReading`).
   The ids of the platform's own namespaces (`display`, `input`, `sense`, `photo`, `host`, ... ) cannot be plugin ids.
2. **No override.** A plugin may define only `types`, `enums` and `capability` in `contract.toml`; topics, permission classes and colours belong to the platform.
   A name that already exists is a conflict and the plugin is refused. Two plugins with the same id, or a board id that exists already, are conflicts too.
3. **Permissions are the platform's.** Every capability declares one of the four permission classes (`read`, `control`, `capture`, `network`);
   the Hub checks them for plugin capabilities exactly as for its own. A plugin cannot add a fifth class or skip the check.
4. **Contract version.** `requires_contract` must equal the platform's `contract_version`. A mismatch refuses the plugin before anything is loaded.
5. **One registry.** The platform registers its own providers with `plugins.registry.register(kind, cls)` at import time; a plugin's `register(reg)`
   receives a registrar whose `add(kind, cls)` only accepts kinds in its namespace. Providers are registered all-or-nothing per plugin.

## Writing a provider

A provider is a subclass of `sim.node.Provider`; methods are `m_<name>(args) -> result` (sync or async, raise `hub.client.RpcError` to fail).

```python
from sim.node import Provider

class Thermostat(Provider):
    @classmethod
    def make_source(cls, node, sandbox):          # the thing that talks to the outside world
        return FakeThermostat() if sandbox else RealThermostat()

    @staticmethod
    def spec_defaults(node):                      # values filled into the capability's spec
        return {"min_c": node.source("acme.thermostat").min_c}

    async def m_read(self, args):
        return await self.source.read()           # self.source == node.source(self.kind)

    async def on_connect(self): ...               # called when the node is online (start warm-up work)
    async def on_close(self): ...                 # called on shutdown (stop background work)

def register(reg):
    reg.add("acme.thermostat", Thermostat)
```

- `SimNode(..., sources={"acme.thermostat": fake})` injects a source (tests); `sandbox=True` (workbench simulated devices, the simulation field of vibe,
  the pre-deploy simulation check, `weave demo`) makes `make_source` return fixture data and never touch the host.
- `SimNode(..., options={...})` carries provider options (poll intervals) that the platform does not interpret.
- A provider may offer named status sources to `host.actions` (`status_builtins()` returning `{name: async callable}`) and demo actions for the sandbox
  (`sandbox_host_actions()`); see `SPEC-HOST-ACTIONS.md`.
- A provider class may define `source_from_fixture(path)`; then `weave sim <board> --fixture <kind>=<file>` answers from that file.

## Boards and apps

`boards/*.toml` of a plugin are found by `weave sim`, the workbench and the Hub next to the platform's own. `apps/` of a plugin is listed beside the platform's
`examples/` and your workspace; every list says where an app comes from (example, mine, plugin). When the workspace is also a plugin's `apps/` folder it is listed once, as the workspace.

## Contract of a plugin

`contract.toml` uses the same syntax as `contract/capabilities.toml` (types, enums, `[capability."<id>.<name>"]` with `permission`, `spec`, `methods`, `data`),
plus an optional `label` (the name shown in the workbench and in deploy plans). See `tests/plugin_demo/` for a complete small plugin and
`tests/test_plugins.py` for what is guaranteed.
