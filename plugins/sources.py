"""Where boards and apps come from. Apps come from **app sources** (plugins/appsource.py is the interface): the platform's examples
(examples/, versioned with the platform) and the workspace (a plain folder; every app in it is its own git repository with app.toml at its
root) are the two built-in ones (plugins/gitsource.py), and a plugin can add more (plugin.toml `[extensions.app_source."<plugin>.<name>"]`, the extension points of plugins/extensions.py).
Everything that lists, loads or deploys an app (Hub, workbench, deploy, vibe) asks here instead of looking at one hard-coded folder."""
import os
from pathlib import Path

import plugins
from contract import boardlib
from plugins.appsource import EXAMPLE, WORKSPACE
from plugins.gitsource import GitAppSource

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = ROOT / "examples"


def examples_source():
    return GitAppSource(EXAMPLE, EXAMPLES_DIR, ROOT)


def workspace_source(folder=None):
    return GitAppSource(WORKSPACE, folder if folder is not None else plugins.workspace_dir())


def app_sources():
    """Every app source, in precedence order: workspace, examples, then the plugins' (the first one with a name wins, so a plugin cannot
    shadow your own apps). The workspace is listed even when its folder does not exist yet (the first `weave app new` creates it; a
    running Hub then sees the new apps)."""
    from plugins import extensions
    extensions.load()
    return [workspace_source(), examples_source()] + extensions.get("app_source")


def find_app(name):
    """(AppSource, app dir) of the first source with a working copy that has an app called `name`, or (None, None).
    (A source without a working folder, a plugin's service for instance, has nothing to run or test locally.)"""
    for s in app_sources():
        loc = s.locate(name)
        if loc and loc.dir:
            return s, loc.dir
    return None, None


def resolve_cli_folder(name):
    """The folder for a CLI folder argument (`weave hub --app DIR`, `weave app run DIR`), or None.

    The argument is a folder: a folder with an app.toml in it is used as it is, whatever form the path
    takes — `good`, `./good` and `examples/good` all name that folder itself, as the public release did
    (a bare name is a folder in the current directory there, never a same-named app elsewhere). Only when
    no such folder is there is the name looked up in the app sources, as `resolve_app` does."""
    p = Path(name).expanduser()
    if (p / "app.toml").is_file():
        return p.resolve()
    return resolve_app(name)


def resolve_app(name):
    """The app folder for a name or an explicit folder path, or None when there is none.

    The one way every command finds an app (run, test, pack on the command line; the Hub's deploy and control ask the same
    sources in the same order): an explicit path (with a separator, or starting with ".", with an app.toml in it) is used
    as it is; otherwise the first source with an app called `name` (workspace before examples)."""
    p = Path(name).expanduser()
    if (os.sep in name or name.startswith(".")) and (p / "app.toml").is_file():
        return p.resolve()
    _, d = find_app(name)
    return d


BUILTIN, MINE = boardlib.BUILTIN, boardlib.MINE
PACK = "pack:"                          # origin of a model that comes from a board pack: "pack:<folder name>"


def board_packs():
    """The folders of the board packs named by the `boards` setting (each a folder with a board.toml), in the order given."""
    return [Path(p).expanduser() for p in plugins.board_pack_paths()]


def pack_board_id(pack):
    """The board id of a pack (the `id` of its board.toml), or None when it cannot be read."""
    import tomllib
    try:
        return tomllib.loads((Path(pack) / "board.toml").read_text(encoding="utf-8")).get("id")
    except (OSError, tomllib.TOMLDecodeError):
        return None


def board_sources():
    """[(folder, origin)] of every folder with board descriptions, in precedence order: the platform's own boards/ (the host services and the boards of the tests,
    origin "builtin"), the folders of the `boards` setting (a board pack, a folder with a board.toml, is one board; any other folder holds <id>.toml files; origin
    "pack:<name of the folder>": the boards that are maintained in a repository of their own, next to the platform and not in it), each plugin's (origin "plugin:<id>"), then my models, the `boards_dir` setting (origin "mine"; listed only once
    the folder exists). When a model id exists in more than one folder the first one wins."""
    out = [(ROOT / "boards", BUILTIN)]
    out += [(p, PACK + p.name) for p in board_packs() if p.is_dir()]      # a board pack (a folder with a board.toml) or a plain folder of <id>.toml files
    out += [(p.boards_dir, "plugin:" + p.id) for p in plugins.discover().loaded if p.boards_dir.is_dir()]
    mine = plugins.boards_dir()
    if mine.is_dir():
        out.append((mine, MINE))
    return out


def board_dirs():
    """Folders with board descriptions: the core's first, then each plugin's, then my models (boards_dir)."""
    return [d for d, _ in board_sources()]
