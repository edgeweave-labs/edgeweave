# Plugins

A plugin adds capability kinds, providers, boards, app sources, commands, parts of the workbench and devices to try apps on to EdgeWeave without touching the platform repository.
The platform never imports a plugin by name: it reads a list, validates every plugin as a whole, and lets the plugin register
what it provides through the same registries the platform uses for its own capabilities.

Everything a plugin adds is namespaced. A plugin cannot override anything the platform defines; when a name clashes the plugin is
refused (all of it, not half of it) and the reason is printed.

## Layout

```
<plugin>/
  plugin.toml     id, name, version, the lowest contract version it works with, provider modules
  contract.toml   capability kinds, types and enums the plugin adds (optional)
  <package>/      Python package with the providers (any name; listed in plugin.toml)
  boards/         board or service-node descriptions (optional)
  config/         configuration examples (optional)
  <package>/      Python package with an app source (optional; listed in plugin.toml, see "App sources")
```

`plugin.toml`:

```toml
id = "acme"                         # namespace: lowercase letters, digits, underscore
name = "Acme extras"
version = "0.1.0"
requires_contract = 0               # the lowest contract_version the plugin works with; refused only when the platform's is lower
providers = ["acme_edgeweave.providers"]   # modules imported when a node is built; each has register(reg)
# python_path = ["."]               # folders (relative to the plugin) added to sys.path; default: the plugin folder itself
```

## Loading

The list of plugins comes from `~/.config/edgeweave/edgeweave.toml`:

```toml
plugins = ["~/src/acme-edgeweave"]
```

(`bin/weave config set plugins ~/src/acme-edgeweave` writes it; see [configuration.md](../reference/configuration.md)) or from the environment variable
`EDGEWEAVE_PLUGINS` (paths separated by `:`; it replaces the file's list, an empty value means no plugin).
`weave plugins` shows what is loaded, what was refused and why, and where apps come from. With no plugin configured the platform runs completely.

## Plugins carry no apps

A plugin brings capabilities, providers, boards and app sources, never apps themselves. The platform has two built-in app sources: its `examples/`
and the workspace, where every app is a git repository of its own with its own tests (see [configuration.md](../reference/configuration.md)).
A plugin folder that still has an `apps/` folder is refused, with the reason. An app that needs a plugin's capability simply declares it in
`app.toml`; its tests run with `weave app test <app>`, which puts the loaded plugins on the import path. To offer apps from somewhere else, a
plugin provides a *source* of apps (next section) instead of putting apps into its own folder.

## Rules

1. **Namespace.** A capability kind starts with `<id>.` (`acme.thermostat`); a type or enum name starts with the CamelCase id (`AcmeReading`).
   The ids of the platform's own namespaces (`display`, `input`, `sense`, `photo`, `host`, ... ) cannot be plugin ids.
2. **No override.** A plugin may define only `types`, `enums` and `capability` in `contract.toml`; topics, permission classes and colours belong to the platform.
   A name that already exists is a conflict and the plugin is refused. Two plugins with the same id, or a board id that exists already, are conflicts too.
3. **Permissions are the platform's.** Every capability declares one of the four permission classes (`read`, `control`, `capture`, `network`);
   the Hub checks them for plugin capabilities exactly as for its own. A plugin cannot add a fifth class or skip the check.
4. **Contract version.** `requires_contract` is the **lowest** contract version the plugin works with (`>=`): the platform loads it when its own `contract_version` is the same or higher, so a platform that moves on does not lock out a plugin that still works. A platform with a lower version refuses the plugin before anything is loaded.
5. **One registry.** The platform registers its own providers with `plugins.registry.register(kind, cls)` at import time; a plugin's `register(reg)`
   receives a registrar whose `add(kind, cls)` only accepts kinds in its namespace. Providers are registered all-or-nothing per plugin.
   The capabilities of a device (its screen, buttons, sensors, sleep) are not in that table. A class of node that stands for a device, for example the simulated
   devices of a plugin, is a subclass of `hostnode.node.HostNode` and names their providers itself in `provider_class(kind)`.

## Writing a provider

A provider is a subclass of `plugins.provider.Provider`; methods are `m_<name>(args) -> result` (sync or async, raise `hub.client.RpcError` to fail).

```python
from plugins.provider import Provider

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

- `HostNode(..., sources={"acme.thermostat": fake})` injects a source (tests); `sandbox=True` (`weave service --sandbox`, and wherever an app is only tried) makes `make_source` return fixture data and never touch the host.
- `HostNode(..., options={...})` carries provider options (poll intervals) that the platform does not interpret.
- A provider may offer named status sources to `host.actions` (`status_builtins()` returning `{name: async callable}`) and demo actions for the sandbox
  (`sandbox_host_actions()`); see [host-actions.md](../reference/host-actions.md).
- A provider class may define `source_from_fixture(path)`; then `weave service <board> --fixture <kind>=<file>` answers from that file.

## App sources

An **app source** is a place apps come from. The Hub, the workbench and `weave deploy` ask the sources instead of one fixed
folder, so a source that a plugin adds behaves like the built-in ones: its apps are listed (with the source's name), checked, deployed to a device
and read back. The two built-in sources are the workspace (label "Mine") and `examples/` (label "Example"); a plugin's sources come after them, so a
plugin cannot shadow an app of yours. App sources are one **extension point** (`plugins/extensions.py`): a plugin declares what it adds to a point in
`plugin.toml`, one table per object named `<plugin id>.<name>`, and its module adds the object when the platform asks for it. Other points will use the
same declaration and the same `register_extensions(reg)`.

```toml
[extensions.app_source."acme.templates"]   # point "app_source", then the name; it starts with the plugin id
label = "Acme templates"            # what people see next to an app (the pill in the workbench, `weave plugins`)
tag = "other"                       # example | mine | other (default other)
module = "acme_edgeweave.sources"   # imported when apps are listed; its register_extensions(reg) adds the source
```

```python
from plugins.appsource import AppLoc, AppSource, SourceError

class Templates(AppSource):
    def list_apps(self):                 # [{id, summary, tags, version}], plus name, mark, i18n when app.toml has them; version = the latest one, None when there is none
        ...
    def locate(self, name):              # the AppLoc of an app of this source, or None
        return AppLoc(self, name) if name in self.names else None
    def resolve(self, loc, version=None):    # the id of a version (None = the latest); raise SourceError(text) when there is none
        ...
    def versions(self, loc, limit=20):   # newest first: [{version, short, at, subject}]
        ...
    def extract(self, loc, version, dest):   # write the files of that version (app.toml, main.lua, ...) into the folder `dest`
        ...

def register_extensions(reg):
    reg.add("app_source", "acme.templates", Templates())    # only a point and name that plugin.toml declares are accepted
```

- A **version** is whatever your source calls one (the built-in sources use a git commit). It never changes: the Hub takes the files out once and
  keeps them by version. Its id is text of letters, digits, `.`, `_` and `-`; the first eight characters are what people see.
- `subject`, `commit_time`, `dirty` (changes in a working copy that would not go live) and `content_ids` (two versions with the same files have the
  same id) have defaults that are right for a source without a working copy; override them when you can say more. `app_dirs()` is for a source that has
  working folders the workbench can run; a source without one has nothing to run or test locally and is only used for checking and deploying.
- The platform fills in `kind` (the declared name), `label`, `tag` and `origin` (`plugin:<id>`). `weave plugins` lists every source with its name.
- A plugin imports only `plugins.appsource` (`AppSource`, `AppLoc`, `SourceError`, the tags): nothing from `hub/` or the other internal modules.
- If a plugin's module fails to import, only that plugin's extensions are skipped; the reason is printed once and `weave plugins` shows it. Declaration
  mistakes in `plugin.toml` (an unknown point, a name that does not start with the plugin id, an unknown `tag`, no `module`) refuse the plugin as a whole.
- The code of a source lives in the plugin's own repository. The open-source repository never contains it or the address of the service behind it.
- `tests/plugin_appsource/` is a complete small example (a source without git) and `tests/test_app_sources.py` runs it all the way to a read-back from a device.

## A command

The point `cli_command` adds a command to `weave`. plugin.toml names it, so `weave --help` lists it, and the code of the plugin is loaded only when somebody asks for that command.
A command of the platform cannot be replaced.

```toml
[extensions.cli_command."acme.hello"]
command = "hello"                    # weave hello
label = "say hello"                  # its line in `weave --help`; a text `cli.help.hello` of the plugin translates it
module = "acme_edgeweave.commands"
```

```python
from cli.command import Command

class Hello(Command):
    command = "hello"
    def add_arguments(self, parser): ...     # an argparse parser that has --json and --hub-file already
    def run(self, args): ...                 # returns the exit code

def register_extensions(reg):
    reg.add("cli_command", "acme.hello", Hello())
```

`cli/report.py` and `cli/tool.py` have what the platform's own commands use (the short output, the connection to the Hub).

## A part of the workbench

The point `workbench_part` adds routes, scripts and style sheets to the workbench (`workbench/part.py`).

```python
from pathlib import Path
from plugins.offers import PLAIN
from workbench.httpd import json_response
from workbench.part import Part

class Notes(Part):
    static = Path(__file__).parent / "page"          # only the files named below are served, at /part/<plugin id>/<file>
    scripts = ("notes.js",)
    styles = ("notes.css",)
    routes = {("GET", "/api/notes"): PLAIN}          # every route of `mount` with its kind (workbench/routes.py): a program that offers only some kinds refuses the others
    def mount(self, wb, get, post):
        @get("/api/notes")
        async def notes(req):
            return json_response({"notes": []})

def register_extensions(reg):
    reg.add("workbench_part", "acme.notes", Notes())
```

A script fills the places that the page keeps open: `Parts.add("<place>", thing)`. The places and what each one takes are listed at the top of
`workbench/static/parts.js`; without a plugin nothing is shown there. The scripts run after the page's own helpers (`window.EW`, `T()`) and before the first page is drawn.

### A widget for the home page

The place `home.widget` offers a card for the workbench's home page. The user puts it there with **Add a widget**; it is never on the page by itself.

```js
Parts.add('home.widget', {
  id: 'acme.tickets', title: 'Tickets', about: 'How many tickets are open.',        // the list of "Add a widget"
  render() {                                                                        // called when the card is drawn; the element is yours
    const el = EW.h('div', {});
    const read = async () => {
      if (el.isConnected || !el.childNodes.length) el.textContent = (await EW.api('/api/acme/tickets')).open;
      setTimeout(() => el.isConnected && read(), 60000);                             // it stops when the card has left the page
    };
    read();
    return el;
  },
});
```

The data comes from a route of the same part. Say when something could not be read and from when old data is: a smaller number would hide things.

## Devices to try apps on

The platform has no device to spare: an app is looked at and debugged on a physical one, and the check before an install says that the version was not tried first. The point `try_out`
(`plugins/tryout.py`) lets a plugin bring devices for that. Its object answers three questions:

| Method | Asked by | Returns |
|---|---|---|
| `attach(deployer)` | the live Hub, once | an `Attached`: starts and stops the devices with the Hub, says which names are its, runs a version before its install (`check`), and answers the methods of `hub.deploy` and `hub.devices` that are about such devices (`methods`; the contract lists them, and without the plugin nobody answers) |
| `trials(engine)` | vibe mode | a `vibe.trials.Trials`: where a round runs the app, how the workbench judges it, what the agent's prompt says about it and which more commands the agent may use |
| `check_app(...)` | `weave vibe check` | the result and its lines |

- A device of the plugin has a name in the Hub like any other. One with an owner (an app) runs that app's working folder and nothing else; one without is installed on like a physical device.
- What an owned device asks of the Hub is limited by the Hub (`hub/scope.py` `TryOutScope`): it reads, because the app on it has not been installed by anybody. Of
  another device it gets what that device publishes and can call nothing, whatever the permission class says; of a service of this computer (a model with `chip = "host"`) it can also call what is
  not of the class `control`. An app that is tried out in a process of the Hub gets the same scope from whoever starts it (`AppHost(..., scope=...)`). So a method of a service that changes
  something belongs in a capability of the class `control`; installed apps still share it, because only the outputs of a device belong to one app at a time. A device says what it has, so one without a system layer does not declare `sys.install` or `sys.app`; an app that needs the system then does not fit on it.
- `drafts` tells the page why there is no picture yet: `note` (a stored message, `hub/msg.py`) and, when something is missing on the computer, `command`. `appinstall.push` puts the files of an app
  on a device with a system layer.
- The first plugin that has some is used. `tests/plugin_tryout/` is a complete small example.

## Texts

`i18n = "i18n"` in plugin.toml names a folder `<language>/*.json` like the platform's. Its keys are added to the catalogs of the command line, the server and the page; a key the platform has
already keeps the platform's text.

## Boards

`boards/*.toml` of a plugin are found by `weave service`, the workbench and the Hub next to the platform's own.

## Contract of a plugin

`contract.toml` uses the same syntax as `contract/capabilities.toml` (types, enums, `[capability."<id>.<name>"]` with `permission`, `spec`, `methods`, `data`),
plus an optional `label` (the name shown in the workbench and in deploy plans) and the mark of the next section. See `tests/plugin_demo/` for a complete small plugin and
`tests/test_plugins.py` for what is guaranteed.

### Methods that are the owner's decision

A permission class says what a method touches, not whose decision it is: switching a lamp and approving somebody's work are both `control`. Mark a method that answers, approves, sends or orders
something in the owner's name:

```toml
[capability."acme.requests".methods.approve]
owner_decision = true
args   = { id = "text" }
result = { ok = "bool" }
```

The Hub then refuses it to everybody except the owner's own tools and the apps the owner named in [`owner_apps`](../reference/configuration.md#apps-that-may-decide-for-you), before the request
reaches the provider. The caller gets `denied: ` and a sentence that an app can show as it is. Reading (`list`) is not marked; neither is a method that only converts what the caller brought.
A key the platform does not know in a method is an error, so a misspelled mark does not leave the method open.

A Hub that is older than this mark does not know it and forwards the call. A provider whose method must never run without the check finds out by calling the method itself through the Hub when it has
connected: `denied:` means that this Hub holds such calls back; when the call arrives at the provider instead, it does not. (A provider names no app, so a Hub with the check always refuses it.)
