"""Discovery of plugins: read the list, validate each plugin as a whole, accept or reject it with a reason.

A plugin is accepted only if every check passes. Nothing is half-loaded: a rejected plugin contributes no
capability kinds, no boards, no apps and no providers, and `Discovery.rejected` says why.
"""
import os
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ALLOWED_PLUGIN_KEYS = {"id", "name", "version", "summary", "requires_contract", "python_path", "providers"}
ALLOWED_CONTRACT_KEYS = {"types", "enums", "capability"}
RESERVED_IDS = {"core", "plugin", "plugins", "sim", "hub", "weave"}
CONFIG_ENV, PLUGINS_ENV, WORKSPACE_ENV = "EDGEWEAVE_CONFIG", "EDGEWEAVE_PLUGINS", "EDGEWEAVE_WORKSPACE"


class PluginError(Exception):
    pass


def config_path():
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
    global _discovery
    _discovery = None
    import contract
    contract.reset()
    from plugins import registry
    registry.reset_plugins()


def plugin_paths():
    if "plugins" in _override:
        return list(_override["plugins"])
    env = os.environ.get(PLUGINS_ENV)
    if env is not None:
        return [p for p in env.split(os.pathsep) if p.strip()]
    paths = read_config().get("plugins", [])
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise PluginError("%s: `plugins` must be a list of paths" % config_path())
    return paths


def secrets_dir():
    """Folder of secret env files. edgeweave.toml `secrets_dir`, default ~/.config/edgeweave."""
    raw = read_config().get("secrets_dir")
    return Path(raw).expanduser() if raw else Path.home() / ".config" / "edgeweave"


def secrets_file(key, default_name):
    """A secrets file: edgeweave.toml `<key>` if set (explicit path), else <secrets_dir>/<default_name>.
    Keys in use: `secrets` (hub LAN node keys, default secrets.env), `ha_secrets` (Home Assistant credentials, default ha.env)."""
    raw = read_config().get(key)
    return Path(raw).expanduser() if raw else secrets_dir() / default_name


def workspace_apps_dir():
    """Folder that holds the user's own apps (one sub-folder per app). It must be named `apps`: its parent is the
    workspace root, the git repository that versions the apps (deploy, vibe)."""
    if "workspace" in _override:
        raw = _override["workspace"]
    else:
        raw = os.environ.get(WORKSPACE_ENV) or read_config().get("workspace") or "~/.local/share/edgeweave/apps"
    p = Path(str(raw)).expanduser()
    if p.name != "apps":
        raise PluginError("workspace must be a folder named `apps` (its parent is the workspace repository): %s" % p)
    return p


def workspace_root():
    return workspace_apps_dir().parent


def ensure_workspace():
    """Create the workspace (its `apps/` folder) and make it a git repository when it is not inside one already,
    so apps made by `weave app new` and vibe can be versioned and deployed. Returns the workspace root."""
    import subprocess
    apps = workspace_apps_dir()
    root = apps.parent
    apps.mkdir(parents=True, exist_ok=True)
    inside = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if inside.returncode != 0 or Path(inside.stdout.strip()).resolve() != root.resolve():
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    gi = root / ".gitignore"
    wanted = ["out/", "/bin", "/.agents", "/AGENTS.md"]
    have = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    missing = [w for w in wanted if w not in have]
    if missing:
        gi.write_text("\n".join(have + missing) + "\n", encoding="utf-8")
    for name in ("bin", ".agents", "AGENTS.md"):        # vibe 的 agent 在工作區裡工作：用連結看得到平台的工具和說明（唯讀，不進 git）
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
        self.apps_dir = root / "apps"

    def board_ids(self):
        return sorted(p.stem for p in self.boards_dir.glob("*.toml")) if self.boards_dir.is_dir() else []

    def merge_into(self, contract):
        contract["types"].update(self.fragment["types"])
        contract["enums"].update(self.fragment["enums"])
        contract["capabilities"].update(self.fragment["capabilities"])

    def describe(self):
        return {"id": self.id, "name": self.name, "version": self.version, "path": str(self.root),
                "kinds": sorted(self.fragment["capabilities"]), "boards": self.board_ids(),
                "apps_dir": str(self.apps_dir) if self.apps_dir.is_dir() else None}


class Discovery:
    def __init__(self):
        self.loaded = []            # [Plugin]
        self.rejected = []          # [{"path", "id", "reason"}]

    def get(self, plugin_id):
        return next((p for p in self.loaded if p.id == plugin_id), None)


def discover():
    global _discovery
    if _discovery is None:
        _discovery = _discover(plugin_paths())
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
        raise PluginError("plugin.toml needs `requires_contract` (integer: the core contract_version it was written for)")
    if need != base["version"]:
        raise PluginError("plugin needs core contract version %d but this core provides %d" % (need, base["version"]))
    for key in ("providers",):
        v = meta.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise PluginError("`%s` must be a list of module names" % key)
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
    try:
        frag["capabilities"] = gen.parse_capabilities(raw.get("capability", {}))
    except (KeyError, TypeError) as e:
        raise PluginError("contract.toml: malformed capability definition (%s)" % e) from None
    merged = {k: dict(v) if isinstance(v, dict) else v for k, v in base.items()}
    merged["types"] = {**base["types"], **frag["types"]}
    merged["enums"] = {**base["enums"], **frag["enums"]}
    merged["capabilities"] = {**base["capabilities"], **frag["capabilities"]}
    problems = gen.find_problems(merged)
    if problems:
        raise PluginError("contract.toml: " + "; ".join(problems))
    return frag
