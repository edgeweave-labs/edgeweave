"""Where ESP-IDF is, for `weave device build` and `weave device doctor`.

Only places that Espressif's own installation makes are looked at. No folder layout of a particular machine is assumed: an ESP-IDF that stands anywhere is found as soon as its
install.sh has run once, because install.sh records it in <tools folder>/idf-env.json.
"""
import json
import os
import shlex
import subprocess
from pathlib import Path

from cli.lang import T
from hub.crashdecode import tools_root

IDF_VERSION = "v5.5.2"                      # the firmware is built with this release and no other
NAMED = "EDGEWEAVE_IDF_DIR"
REPO = "https://github.com/espressif/esp-idf.git"


def version_of(folder):
    """The release an ESP-IDF folder holds ("v5.5.2"), "" when it is not exactly a release: version.txt of a release archive, else the tag of a clone (the order Espressif uses)."""
    try:
        return (Path(folder) / "version.txt").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        pass
    if not (Path(folder) / ".git").exists():                     # a folder inside another repository would answer with the tag of that one
        return ""
    try:
        return subprocess.run(["git", "-C", str(folder), "describe", "--tags", "--exact-match"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _recorded():
    """The folders install.sh has recorded. The record says "5.5" for every 5.5.x, so the caller still has to look at the version. A file that cannot be read records nothing."""
    try:
        records = json.loads((tools_root() / "idf-env.json").read_text(encoding="utf-8"))["idfInstalled"].values()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    return [Path(r["path"]) for r in records if isinstance(r, dict) and isinstance(r.get("path"), str)]


def idf_dir():
    """EDGEWEAVE_IDF_DIR (never replaced by another one) > the activated one ($IDF_PATH) > the recorded ones, both only with the right version > the folder a new one is put into."""
    if os.environ.get(NAMED):
        return Path(os.environ[NAMED]).expanduser()
    active = [Path(os.environ["IDF_PATH"])] if os.environ.get("IDF_PATH") else []
    for d in active + _recorded():
        if (d / "export.sh").is_file() and version_of(d) == IDF_VERSION:
            return d
    return Path.home() / "esp" / ("esp-idf-" + IDF_VERSION)


def how_to_get(folder):
    """What to do when `folder` (the answer of idf_dir) does not hold the right ESP-IDF: commands that work on any machine."""
    if os.environ.get(NAMED):
        return T("cli.device.doc.idf_named_fix", name=NAMED, version=IDF_VERSION)
    d = shlex.quote(str(folder))
    return T("cli.device.doc.idf_fix", name=NAMED, command="git clone -b %s --depth 1 --recurse-submodules --shallow-submodules %s %s && %s/install.sh esp32s3" % (IDF_VERSION, REPO, d, d))
