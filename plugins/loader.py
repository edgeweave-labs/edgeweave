"""Discovery of plugins: read the list, validate each plugin as a whole, accept or reject it with a reason.

A plugin is accepted only if every check passes. Nothing is half-loaded: a rejected plugin contributes no
capability kinds, no boards, no apps and no providers, and `Discovery.rejected` says why.
"""
import difflib
import json
import os
import re
import sys
import tomllib
from pathlib import Path

import i18n
from plugins import extensions, offers

ROOT = Path(__file__).resolve().parent.parent
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")
ALLOWED_PLUGIN_KEYS = {"id", "name", "version", "summary", "requires_contract", "python_path", "providers", "extensions", "i18n"}
ALLOWED_CONTRACT_KEYS = {"types", "enums", "capability"}
ALLOWED_METHOD_KEYS = {"summary", "args", "result", "owner_decision"}
RESERVED_IDS = {"core", "plugin", "plugins", "sim", "hub", "weave"}
CONFIG_ENV, PLUGINS_ENV, WORKSPACE_ENV = "EDGEWEAVE_CONFIG", "EDGEWEAVE_PLUGINS", "EDGEWEAVE_WORKSPACE"
BOARDS_ENV = "EDGEWEAVE_BOARDS_DIR"


class PluginError(Exception):
    pass


def config_path():
    if offers.folder():
        return offers.folder() / "edgeweave.toml"
    env = os.environ.get(CONFIG_ENV)
    return Path(env).expanduser() if env else Path.home() / ".config" / "edgeweave" / "edgeweave.toml"


def read_config():
    """The user's edgeweave.toml as a dict ({} when the file does not exist)."""
    p = config_path()
    if not p.exists():
        return {}
    try:
        with open(p, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise PluginError("cannot read %s: %s" % (p, e)) from None


_override = {}          # set by configure(): {"plugins": [...], "workspace": path}
_discovery = None
_snapshot = None        # (plugin paths, {root: (plugin.toml stamp, contract.toml stamp)}) the cached discovery was read from

PERMISSION_MODES = ("auto", "ask", "deny")
DEFAULT_WORKSPACE = "~/.local/share/edgeweave/apps"
DEFAULT_BOARDS = "~/.local/share/edgeweave/boards"
DEFAULT_SECRETS_DIR = "~/.config/edgeweave"

# Every key of edgeweave.toml: how it is read, which environment variable (if any) overrides the file, the default.
# `weave config` prints this table with the effective value and where it came from; docs/reference/configuration.md describes it.
SETTINGS = {
    "plugins":    {"kind": "list", "env": PLUGINS_ENV, "default": [],
                   "doc": "folders of plugins (each has a plugin.toml); the environment variable holds paths separated by `:` and replaces the file's list"},
    "boards":     {"kind": "list", "env": "EDGEWEAVE_BOARDS", "default": [],
                   "doc": "folders of board packs (each has a board.toml and, for a board with firmware, an idf/ project): the board sources `weave device build|flash` and the model library read; the environment variable holds paths separated by `:` and replaces the file's list"},
    "workspace":  {"kind": "path", "env": WORKSPACE_ENV, "default": DEFAULT_WORKSPACE,
                   "doc": "folder that holds your own apps; every sub-folder with an app.toml is an app and its own git repository"},
    "boards_dir": {"kind": "path", "env": BOARDS_ENV, "default": DEFAULT_BOARDS,
                   "doc": "folder of your own models (one board profile .toml per model; `weave board import` writes here); listed next to the platform's boards/"},
    "secrets_dir": {"kind": "path", "env": None, "default": DEFAULT_SECRETS_DIR,
                    "doc": "folder of secret env files (device builds read the board's env file from here)"},
    "secrets":    {"kind": "path", "env": None, "default": "<secrets_dir>/secrets.env",
                   "doc": "LAN node keys of the Hub (weave hub --listen-lan)"},
    "ha_secrets": {"kind": "path", "env": "EDGEWEAVE_HA_ENV", "default": "<secrets_dir>/ha.env",
                   "doc": "Home Assistant credentials (HA_URL, HA_TOKEN)"},
    "addr2line":  {"kind": "path", "env": "EDGEWEAVE_ADDR2LINE", "default": "<found on PATH, else in the ESP-IDF tools folder>",
                   "doc": "the Xtensa `xtensa-esp32s3-elf-addr2line` the Hub uses to turn the addresses of a device crash into function, file and line (hub/crashdecode.py); not set: PATH, then the ESP-IDF tools folder"},
    "permissions": {"kind": "modes", "env": None, "default": {},
                    "doc": "how the Live Hub treats each permission class: auto (default), ask (an app needs your yes when it is installed) or deny; `weave config set permissions control=ask network=deny`"},
    "owner_apps": {"kind": "apps", "env": None, "default": [],
                   "doc": "the apps that may decide in your name (methods marked owner_decision), each as <device>/<app id>; the device has to connect with its key; `weave config set owner_apps desk-1/notes`"},
    "clean_deny": {"kind": "list", "env": "EDGEWEAVE_CLEAN_DENY", "default": [],
                   "doc": "deny lists for `make check-clean` (TOML files outside the repository: words that must never appear in it); the environment variable holds files separated by `:`"},
}


def configure(plugins=None, workspace=None):
    """Explicit settings (tests, embedding): replaces the config file and environment for this process."""
    _override.clear()
    if plugins is not None:
        _override["plugins"] = [str(p) for p in plugins]
    if workspace is not None:
        _override["workspace"] = str(workspace)
    reset()


def reset():
    """Forget the discovery result and the merged contract (settings are read again on next use)."""
    global _discovery, _snapshot
    _discovery = None
    _snapshot = None
    i18n.set_extras([])
    import contract
    contract.reset()
    from plugins import registry
    registry.reset_plugins()
    extensions.reset()


def _raw(key):
    """(value, source) of one setting: explicit configure() > environment variable > edgeweave.toml > None (the default applies)."""
    meta = SETTINGS[key]
    if key in _override:
        return _override[key], "set by the program"
    env = os.environ.get(meta["env"]) if meta["env"] and not offers.folder() else None
    if env is not None and (key in ("plugins", "boards") or env != ""):
        return ([p for p in env.split(os.pathsep) if p.strip()] if meta["kind"] == "list" else env), "environment variable %s" % meta["env"]
    val = read_config().get(key)
    if val is not None:
        return val, "edgeweave.toml"
    return None, "default"


def plugin_paths():
    paths = _raw("plugins")[0]
    if paths is None:
        return []
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise PluginError("%s: `plugins` must be a list of paths" % config_path())
    return paths


def board_pack_paths():
    """The board packs named by the `boards` setting (folders; a pack is a repository with a board.toml): [str]. Nothing is loaded or imported from them."""
    paths = _raw("boards")[0]
    if paths is None:
        return []
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise PluginError("%s: `boards` must be a list of paths" % config_path())
    return paths


def _default_folder(default, name):
    """A default folder of the person who runs this, or the one that stands in for it (plugins/offers.py)."""
    return offers.folder() / name if offers.folder() else Path(default).expanduser()


def _path_setting(key, fallback):
    raw = _raw(key)[0]
    if raw is not None and (not isinstance(raw, str) or not raw.strip()):
        raise PluginError("%s: `%s` must be a path" % (config_path(), key))
    return Path(raw).expanduser() if raw else fallback()


def secrets_dir():
    """Folder of secret env files. edgeweave.toml `secrets_dir`, default ~/.config/edgeweave."""
    return _path_setting("secrets_dir", lambda: _default_folder(DEFAULT_SECRETS_DIR, "secrets"))


def secrets_file(key, default_name):
    """A secrets file: the setting `<key>` if set (explicit path), else <secrets_dir>/<default_name>.
    Keys in use: `secrets` (hub LAN node keys, default secrets.env), `ha_secrets` (Home Assistant credentials, default ha.env)."""
    return _path_setting(key, lambda: secrets_dir() / default_name)


def workspace_dir():
    """The workspace: a plain folder (not a git repository) that holds your own apps. Every sub-folder with an `app.toml` is
    an app and its own git repository. The only default is the platform's own: ~/.local/share/edgeweave/apps."""
    return _path_setting("workspace", lambda: _default_folder(DEFAULT_WORKSPACE, "apps"))


def boards_dir():
    """My models: a plain folder of board profiles (one .toml per model). It is not created until the first import.
    The only default is ~/.local/share/edgeweave/boards."""
    return _path_setting("boards_dir", lambda: _default_folder(DEFAULT_BOARDS, "boards"))


def addr2line_setting():
    """The `addr2line` setting (a path to the Xtensa addr2line), or None when it is not set: the Hub then searches PATH and the ESP-IDF tools folder (hub/crashdecode.py)."""
    return _path_setting("addr2line", lambda: None)


def _check_modes(raw):
    """The `permissions` table with every class and mode checked. A mistake is an error, never silently `auto`. An `owner_apps` line below `[permissions]` belongs to that table by the rules of
    TOML; it is no class, and it opens nothing: `setting_problems` tells where it has to stand."""
    import contract
    classes = list(contract.base()["permissions"])
    if not isinstance(raw, dict):
        raise PluginError("%s: `permissions` must be a table such as { control = \"ask\" }" % config_path())
    for cls, mode in raw.items():
        if cls == "owner_apps":
            continue
        if cls not in classes:
            raise PluginError("permissions: there is no class %r (classes: %s)" % (cls, ", ".join(classes)))
        if mode not in PERMISSION_MODES:
            raise PluginError("permissions: %s must be one of %s, not %r" % (cls, ", ".join(PERMISSION_MODES), mode))
    return {c: raw[c] for c in classes if c in raw}


def permission_modes():
    """{permission class: "auto" | "ask" | "deny"} for every class of the contract: the `permissions` setting, `auto` where it says nothing."""
    import contract
    return {**{c: "auto" for c in contract.base()["permissions"]}, **_check_modes(_raw("permissions")[0] or {})}


OWNER_APP_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,31})/([A-Za-z0-9][A-Za-z0-9_-]{0,63})")


def _read_owner_apps(raw):
    """(the entries of an `owner_apps` value that name an app, [what is wrong with the rest])."""
    if not isinstance(raw, list):
        return [], ["owner_apps: must be a list such as [\"desk-1/notes\"]; nobody is named"]
    good = [x for x in raw if isinstance(x, str) and OWNER_APP_RE.fullmatch(x)]
    return list(dict.fromkeys(good)), ["owner_apps: %r is not <device>/<app id>; this entry names nobody" % (x,) for x in raw if x not in good]


def owner_apps():
    """{(device, app id)}: the apps that may decide in the owner's name (hub/perms.py). Empty unless the `owner_apps` setting names some. A mistake in it names nobody, so it only ever closes:
    it does not stop the Hub, on which everything else runs. `setting_problems` has the sentence for it, which the Hub's start and `weave config` print."""
    raw = _raw("owner_apps")[0]
    return frozenset(tuple(x.split("/")) for x in _read_owner_apps([] if raw is None else raw)[0])


def setting_problems():
    """[sentence]: what stands in edgeweave.toml and has no effect: an `owner_apps` entry that names nobody, a key that is no setting, a setting below a `[table]` line (it belongs to that table)."""
    raw, conf = _raw("owner_apps")[0], read_config()
    out = [] if raw is None else _read_owner_apps(raw)[1]
    for key, value in conf.items():
        inside = [k for k in value if k in SETTINGS] if isinstance(value, dict) and key != "owner_apps" else []
        out += ["%s: it stands below the line [%s] and has no effect there; settings come before the first [table] line" % (k, key) for k in inside]
        if key not in SETTINGS and not inside:
            near = difflib.get_close_matches(key, SETTINGS, 1)
            if near or not isinstance(value, dict):
                out.append("%s: there is no such setting, it has no effect%s" % (key, "; did you mean %s?" % near[0] if near else ""))
    return out


def effective_settings():
    """[{key, value, source, env, default, doc}] for `weave config`: the value in effect and where it came from."""
    out = []
    for key, meta in SETTINGS.items():
        raw, source = _raw(key)
        if key in ("plugins", "clean_deny", "boards"):
            value = [str(Path(p).expanduser()) for p in (raw or [])]
        elif meta["kind"] == "modes":
            value = ["%s=%s" % x for x in _check_modes(raw or {}).items()]
        elif meta["kind"] == "apps":
            value = _read_owner_apps([] if raw is None else raw)[0]
        else:
            value = str({"workspace": workspace_dir, "boards_dir": boards_dir, "secrets_dir": secrets_dir,
                         "secrets": lambda: secrets_file("secrets", "secrets.env"),
                         "ha_secrets": lambda: secrets_file("ha_secrets", "ha.env"),
                         "addr2line": lambda: addr2line_setting() or ""}[key]())
        out.append({"key": key, "value": value, "source": source, "env": meta["env"], "default": meta["default"], "doc": meta["doc"]})
    return out


def _toml_value(kind, values):
    if kind == "apps":
        values, wrong = _read_owner_apps(values)
        if wrong:
            raise PluginError(wrong[0])
    if kind in ("list", "apps"):
        return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in values) + "]"
    if kind == "modes":
        pairs = [v.partition("=") for v in values]
        if len({p[0] for p in pairs}) != len(pairs):
            raise PluginError("permissions: a class is given twice")
        return "{ " + ", ".join("%s = %s" % (c, json.dumps(m)) for c, m in _check_modes({p[0].strip(): p[2].strip() for p in pairs}).items()) + " }"
    return json.dumps(values[0], ensure_ascii=False)


def _find_assignment(lines, key):
    """(first, last) line index of the top-level `key = ...` assignment (a value may span lines), or None."""
    pat = re.compile(r"^\s*%s\s*=" % re.escape(key))
    for i, line in enumerate(lines):
        if re.match(r"^\s*\[", line):
            return None                           # reached a table: the key is not at the top level
        if pat.match(line):
            for j in range(i, len(lines)):
                try:
                    if key in tomllib.loads("\n".join(lines[i:j + 1])):
                        return i, j
                except tomllib.TOMLDecodeError:
                    continue
            return None
    return None


def _not_a_table(text, key, hit, path):
    """A key written as a table of its own (`[permissions]`) is read, but it is not one line this module can replace: say so and leave the file alone."""
    if hit is None and re.search(r"^\s*(\[\s*%s\s*\]|%s\s*\.)" % (re.escape(key), re.escape(key)), text, re.M):
        raise PluginError("%s: `%s` is written as a table ([%s]); change it in the file" % (path, key, key))


def set_setting(key, values):
    """Write `key` into edgeweave.toml and keep everything else in the file (comments, other keys, tables). Returns the file path."""
    if key not in SETTINGS:
        raise PluginError("unknown setting %r (known: %s)" % (key, ", ".join(SETTINGS)))
    meta = SETTINGS[key]
    if not values or any(not isinstance(v, str) or not v.strip() for v in values):
        raise PluginError("`%s` needs a value" % key)
    if meta["kind"] == "path" and len(values) != 1:
        raise PluginError("`%s` takes exactly one path" % key)
    path = config_path()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text:
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise PluginError("cannot edit %s: it is not valid TOML (%s)" % (path, e)) from None
    lines = text.splitlines()
    line = "%s = %s" % (key, _toml_value(meta["kind"], values))
    hit = _find_assignment(lines, key)
    _not_a_table(text, key, hit, path)
    if hit:
        lines[hit[0]:hit[1] + 1] = [line]
    else:
        at = next((i for i, l in enumerate(lines) if re.match(r"^\s*\[", l)), len(lines))     # before the first table
        while at > 0 and not lines[at - 1].strip():
            at -= 1                                         # right after the last top-level line, not after the blank gap
        lines.insert(at, line)
        if at + 1 < len(lines) and lines[at + 1].strip():
            lines.insert(at + 1, "")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def unset_setting(key):
    """Remove `key` from edgeweave.toml (the default applies again). Returns True when the file had it."""
    if key not in SETTINGS:
        raise PluginError("unknown setting %r (known: %s)" % (key, ", ".join(SETTINGS)))
    path = config_path()
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    hit = _find_assignment(lines, key)
    _not_a_table(text, key, hit, path)
    if not hit:
        return False
    del lines[hit[0]:hit[1] + 1]
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return True


def ensure_workspace():
    """Create the workspace folder (a plain folder: every app inside is its own git repository) and link the platform's
    tools into it for the vibe agent, which works there: bin, .agents, AGENTS.md (read-only for it, no app, not versioned).
    Returns the workspace folder."""
    root = workspace_dir()
    root.mkdir(parents=True, exist_ok=True)
    for name in ("bin", ".agents", "AGENTS.md"):
        link = root / name
        if not link.is_symlink() and not link.exists() and (ROOT / name).exists():
            link.symlink_to(ROOT / name)
    return root


def ns_prefix(plugin_id):
    """Prefix every type and enum name of a plugin must start with: id `home` -> `Home`, `my_lab` -> `MyLab`."""
    return "".join(part.capitalize() for part in plugin_id.split("_"))


class Plugin:
    def __init__(self, root, meta, fragment):
        self.root = root
        self.id = meta["id"]
        self.name = meta.get("name", self.id)
        self.version = str(meta.get("version", ""))
        self.summary = meta.get("summary", "")
        self.requires_contract = meta["requires_contract"]
        self.provider_modules = list(meta.get("providers", []))
        self.python_path = [root / p for p in ([meta["python_path"]] if isinstance(meta.get("python_path"), str)
                                               else meta.get("python_path", ["."]))]
        self.fragment = fragment                     # {"types", "enums", "capabilities"} (already validated)
        self.boards_dir = root / "boards"
        self.i18n_dir = root / meta["i18n"] if meta.get("i18n") else None      # <lang>/*.json: words of its commands, messages and page parts
        self.extensions = meta.get("extensions", {})      # {point: {id: declaration}} (already validated: plugins/extensions.py)

    def board_ids(self):
        return sorted(p.stem for p in self.boards_dir.glob("*.toml")) if self.boards_dir.is_dir() else []

    def describe(self):
        return {"id": self.id, "name": self.name, "version": self.version, "path": str(self.root),
                "kinds": sorted(self.fragment["capabilities"]), "boards": self.board_ids(), "extensions": {p: sorted(items) for p, items in self.extensions.items()}}


class Discovery:
    def __init__(self):
        self.loaded = []            # [Plugin]
        self.rejected = []          # [{"path", "id", "reason"}]

    def get(self, plugin_id):
        return next((p for p in self.loaded if p.id == plugin_id), None)


def loaded_ids():
    """The ids of the plugins this process runs with; a Hub writes them into its hub.json (plugins/offers.py, check_hub)."""
    return [p.id for p in discover().loaded]


def _file_stamp(path):
    try:
        s = path.stat()
        return (s.st_mtime_ns, s.st_size)
    except OSError:
        return None


def _plugins_snapshot(paths):
    stamps = {}
    for raw in paths:
        root = Path(raw).expanduser()
        stamps[str(root)] = (_file_stamp(root / "plugin.toml"), _file_stamp(root / "contract.toml"))
    return (tuple(paths), stamps)


def discover():
    """The discovered plugins. Re-read from disk when a plugin's plugin.toml or contract.toml changed since
    the last discovery: provider code is only imported later (registry.load_providers), so the contract it is
    checked against must come from the same version of the plugin, not from a snapshot taken at process start."""
    global _discovery, _snapshot
    paths = plugin_paths()
    snapshot = _plugins_snapshot(paths)
    if _discovery is None or snapshot != _snapshot:
        _discovery = _discover(paths)
        _snapshot = snapshot
        import contract
        contract.reset()                    # the merged contract follows the plugins' fragments
        i18n.set_extras([p.i18n_dir for p in _discovery.loaded if p.i18n_dir])
        for r in _discovery.rejected:
            print("plugin rejected: %s (%s): %s" % (r["id"] or "?", r["path"], r["reason"]), file=sys.stderr, flush=True)
    return _discovery


def _discover(paths):
    import contract
    base = contract.base()
    reserved = RESERVED_IDS | {k.split(".")[0] for k in base["capabilities"]}
    out = Discovery()
    kinds = set(base["capabilities"])
    type_names = set(base["types"]) | set(base["enums"])
    boards = {p.stem for p in (ROOT / "boards").glob("*.toml")}
    from contract import boardlib
    for folder in board_pack_paths():            # the core's boards: the platform's own and those of the `boards` setting (a pack: the id in its board.toml; a plain folder: <id>.toml)
        for f in boardlib.board_files(Path(folder).expanduser()):
            try:
                boards.add(tomllib.loads(f.read_text(encoding="utf-8")).get("id") or f.stem)
            except (OSError, tomllib.TOMLDecodeError):
                boards.add(f.stem)
    for raw in paths:
        root = Path(raw).expanduser()
        pid = None
        try:
            plugin = _load_one(root, base, reserved)
            pid = plugin.id
            if out.get(pid):
                raise PluginError("plugin id %r is already loaded from %s" % (pid, out.get(pid).root))
            for kind in plugin.fragment["capabilities"]:
                if kind in kinds:
                    raise PluginError("capability kind %r is already defined (a plugin may not override another definition)" % kind)
            for name in list(plugin.fragment["types"]) + list(plugin.fragment["enums"]):
                if name in type_names:
                    raise PluginError("type name %r is already defined" % name)
            for b in plugin.board_ids():
                if b in boards:
                    raise PluginError("board id %r is already defined" % b)
        except PluginError as e:
            out.rejected.append({"path": str(root), "id": pid, "reason": str(e)})
            continue
        out.loaded.append(plugin)
        kinds |= set(plugin.fragment["capabilities"])
        type_names |= set(plugin.fragment["types"]) | set(plugin.fragment["enums"])
        boards |= set(plugin.board_ids())
    return out


def _load_one(root, base, reserved):
    toml_path = root / "plugin.toml"
    if not toml_path.is_file():
        raise PluginError("no plugin.toml in %s" % root)
    try:
        with open(toml_path, "rb") as f:
            meta = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise PluginError("cannot read plugin.toml: %s" % e) from None
    unknown = set(meta) - ALLOWED_PLUGIN_KEYS
    if unknown:
        raise PluginError("plugin.toml has unknown keys: %s" % ", ".join(sorted(unknown)))
    pid = meta.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        raise PluginError("plugin.toml needs `id` (lowercase letters, digits, underscore; starts with a letter)")
    if pid in reserved:
        raise PluginError("plugin id %r is reserved by the core (namespaces already used: %s)" % (pid, ", ".join(sorted(reserved))))
    need = meta.get("requires_contract")
    if isinstance(need, bool) or not isinstance(need, int):
        raise PluginError("plugin.toml needs `requires_contract` (integer: the lowest core contract_version it works with)")
    if need > base["version"]:                # a minimum, not an exact match: a core that is newer than the plugin keeps loading it
        raise PluginError("plugin needs core contract version %d or newer but this core provides %d" % (need, base["version"]))
    for key in ("providers",):
        v = meta.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise PluginError("`%s` must be a list of module names" % key)
    words = meta.get("i18n")
    if words is not None and (not isinstance(words, str) or not (root / words / i18n.DEFAULT).is_dir()):
        raise PluginError("`i18n` must be a folder of the plugin that holds <language>/*.json, at least %s/" % i18n.DEFAULT)
    try:
        meta["extensions"] = extensions.check_declarations(meta.get("extensions", {}), pid)
    except extensions.ExtensionError as e:
        raise PluginError(str(e)) from None
    if (root / "apps").exists():
        raise PluginError("a plugin does not carry apps any more: move each app out of %s into its own git repository in the workspace "
                          "(see docs/guides/write-a-plugin.md)" % (root / "apps"))
    fragment = _load_fragment(root / "contract.toml", pid, base)
    return Plugin(root, meta, fragment)


def _load_fragment(path, pid, base):
    empty = {"types": {}, "enums": {}, "capabilities": {}}
    if not path.is_file():
        return empty
    from contract import gen
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise PluginError("cannot read contract.toml: %s" % e) from None
    unknown = set(raw) - ALLOWED_CONTRACT_KEYS
    if unknown:
        raise PluginError("contract.toml may only define types, enums and capability; it must not define: %s "
                          "(topics, permissions, colors and the version belong to the core)" % ", ".join(sorted(unknown)))
    prefix = ns_prefix(pid)
    frag = {"types": {k: dict(v) for k, v in raw.get("types", {}).items()},
            "enums": {k: list(v) for k, v in raw.get("enums", {}).items()}, "capabilities": {}}
    for name in list(frag["types"]) + list(frag["enums"]):
        if not name.startswith(prefix):
            raise PluginError("type or enum %r must start with the plugin namespace %r" % (name, prefix))
        if name in base["types"] or name in base["enums"]:
            raise PluginError("type or enum %r overrides a core definition" % name)
    for kind, cap in raw.get("capability", {}).items():
        if not kind.startswith(pid + "."):
            raise PluginError("capability kind %r must start with the plugin namespace %r" % (kind, pid + "."))
        if kind in base["capabilities"]:
            raise PluginError("capability kind %r overrides a core definition" % kind)
        if "permission" not in cap:
            raise PluginError("capability %r must declare `permission` (one of the four core classes)" % kind)
        if cap["permission"] not in base["permissions"]:
            raise PluginError("capability %r: permission %r is not one of the four core classes (%s)" % (kind, cap["permission"], ", ".join(base["permissions"])))
        for name, m in cap.get("methods", {}).items():
            extra = set(m) - ALLOWED_METHOD_KEYS
            if extra:                                       # a misspelled owner_decision must not become a method that everybody may call
                raise PluginError("capability %r: method %s has unknown keys: %s" % (kind, name, ", ".join(sorted(extra))))
            if not isinstance(m.get("owner_decision", False), bool):
                raise PluginError("capability %r: method %s: owner_decision is true or false" % (kind, name))
    try:
        frag["capabilities"] = gen.parse_capabilities(raw.get("capability", {}))
    except (KeyError, TypeError) as e:
        raise PluginError("contract.toml: malformed capability definition (%s)" % e) from None
    for kind, cap in raw.get("capability", {}).items():     # the SDK's parser keeps what a device needs to know; who may call is the Hub's business
        for name, m in cap.get("methods", {}).items():
            if m.get("owner_decision"):
                frag["capabilities"][kind]["methods"][name]["owner_decision"] = True
    merged = {k: dict(v) if isinstance(v, dict) else v for k, v in base.items()}
    merged["types"] = {**base["types"], **frag["types"]}
    merged["enums"] = {**base["enums"], **frag["enums"]}
    merged["capabilities"] = {**base["capabilities"], **frag["capabilities"]}
    problems = gen.find_problems(merged)
    if problems:
        raise PluginError("contract.toml: " + "; ".join(problems))
    return frag
