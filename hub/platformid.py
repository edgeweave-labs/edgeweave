"""Which platform is this: the commit of this checkout (with a mark when files were changed since), the SDK it is pinned to and the contract version.

There is no version number of the platform to show; what there is, git knows. Computed once per process, at start: a checkout that is updated under a running Hub does not change what that Hub runs, so the
Hub keeps the answer of its start (hub.json `platform`, the `hub_listen` event of its trace). Without git, or when the folder is not a checkout of its own, the git parts are "unknown".
"""
import functools
import os
import subprocess

import contract
from sdk_path import ROOT, SDK_ROOT

UNKNOWN = "unknown"
GIT_TIMEOUT = 10


def _git(folder, *args):
    """The answer of git about the repository at `folder`, or None (no git, not a repository, only a folder inside another repository)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}          # inside a git hook these point at another repository
    env["GIT_OPTIONAL_LOCKS"] = "0"                                                   # only look, never write its index

    def ask(*a):
        r = subprocess.run(["git", "-C", str(folder), *a], capture_output=True, text=True, timeout=GIT_TIMEOUT, env=env, stdin=subprocess.DEVNULL)
        return r.stdout.strip() if r.returncode == 0 else None
    try:
        top = ask("rev-parse", "--show-toplevel")
        return ask(*args) if top and os.path.realpath(top) == os.path.realpath(folder) else None
    except (OSError, subprocess.SubprocessError):
        return None


def read(root, sdk_root):
    """{"describe", "commit", "dirty", "sdk", "sdk_checkout", "contract_version"}: `sdk` is the commit the platform pins, `sdk_checkout` the one that is really there when it is another one."""
    describe = _git(root, "describe", "--always", "--dirty")
    pin = (_git(root, "ls-tree", "HEAD", "deps/edgeweave-sdk") or "").split()
    pin = pin[2] if len(pin) > 2 and pin[1] == "commit" else UNKNOWN
    there = _git(sdk_root, "rev-parse", "HEAD") or UNKNOWN
    return {"describe": describe or UNKNOWN, "commit": _git(root, "rev-parse", "HEAD") or UNKNOWN, "dirty": describe.endswith("-dirty") if describe else None,
            "sdk": pin, "sdk_checkout": None if there == pin else there, "contract_version": contract.load()["version"]}


@functools.lru_cache(maxsize=1)
def _identity():
    return read(ROOT, SDK_ROOT)


def identity():
    return dict(_identity())
