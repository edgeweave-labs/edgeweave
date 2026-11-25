"""The boards `weave device` can build and flash, and where a build lives.

A board is a **board profile with a `[device]` table** (the short name, the MAC prefix, the secrets file...: contract/board-profile.schema.json, read by
`boardprofile.device_info`). The platform has no table of boards of its own: the profiles come from the sources of plugins/sources.py (the board packs of the `boards`
setting, the platform's own boards/, plugins), and the data about a real board stays in the repository of that board.

A build belongs to the **board pack**: the pack's own SDK (its `deps/edgeweave-sdk` submodule), the pack's own `build/` for the output. The platform runs the build and lends
its build-time tools. So a downstream repository is never held back (or held up) by the SDK version the platform has pinned, and a build never writes into the platform's build/.
`EDGEWEAVE_DEVICE_BUILD=<folder>` moves the output to `<folder>/<board key>/` (tests, scratch builds).
"""
import os
import subprocess
import tomllib
from collections.abc import Mapping
from pathlib import Path

from contract import boardlib, boardprofile
from plugins import sources as board_sources


def scan():
    """{key: info} of every profile that has a `[device]` table, in precedence order (the first one with a key wins).
    info = boardprofile.device_info(...) plus `pack` (the folder of its board pack, None for a profile that is a plain <id>.toml) and `file`.
    My models (a model someone imported) are not looked at: a model of an unknown origin does not get to say how to flash a board."""
    table = {}
    for folder, origin in board_sources.board_sources():
        if origin == boardlib.MINE:
            continue
        for path in boardlib.board_files(folder):
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            info = boardprofile.device_info(data)
            if info is None or info["key"] in table:
                continue
            info.update(pack=str(path.parent) if path.name == "board.toml" else None, file=str(path))
            table[info["key"]] = info
    return table


class BoardTable(Mapping):
    """`device.BOARDS`: key -> info, read from the board profiles every time it is asked (the `boards` setting can change between two commands)."""

    def __getitem__(self, key):
        return dict(scan()[key])

    def __iter__(self):
        return iter(scan())

    def __len__(self):
        return len(scan())

    def __repr__(self):
        return "BoardTable(%s)" % ", ".join(scan())


def pack_sdk(pack):
    """The SDK a board pack pins (its `deps/edgeweave-sdk` submodule), or None when it is not checked out."""
    sdk = Path(pack) / "deps" / "edgeweave-sdk"
    return sdk if (sdk / "contract" / "capabilities.toml").is_file() else None


def build_root(key, pack):
    """The folder a build of this board writes into: `<pack>/build`, or `$EDGEWEAVE_DEVICE_BUILD/<key>`."""
    env = os.environ.get("EDGEWEAVE_DEVICE_BUILD")
    return Path(env).expanduser() / key if env else Path(pack) / "build"


def git_head(path, short=False):
    """The commit of a checkout, "" when it is not one."""
    cmd = ["git", "-C", str(path), "rev-parse"] + (["--short"] if short else []) + ["HEAD"]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
