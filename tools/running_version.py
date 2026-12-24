#!/usr/bin/env python3
"""Which version does the running Live Hub run? For the script (or the person) that updates the platform and wants to be able to go back.

    tools/running_version.py UNIT                      prints the commit; exit code 1 and the reason when it is not certain
    tools/running_version.py UNIT --wait 60            the same after a start: waits until the Hub is up

The checkout does not tell: it may have been changed since the Hub was started. The Hub does: it notes at its start what it runs and writes that into its connection file (`platform` in
<state>/hub.json, hub/platformid.py). The answer counts only when that file is the one of the process that systemd runs as UNIT now. It changes nothing.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HUB_FILE = "hub.json"          # hub/deploystate.py. With --state-dir this file runs alone: a copy of it asks a Hub from before it existed


def default_state_dir():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import sdk_path  # noqa: F401
    from hub import deploystate
    return deploystate.default_state_dir()


def main_pid(unit):
    r = subprocess.run(["systemctl", "--user", "show", "-p", "MainPID", "--value", unit], capture_output=True, text=True, check=True)
    return int(r.stdout.strip() or 0)


def running(path, pid):
    """(commit, None), or (None, why it is not certain)."""
    if not pid:
        return None, "the unit does not run"
    try:
        info = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, "cannot read %s: %s" % (path, e)
    if info.get("mode") != "production" or info.get("pid") != pid:
        return None, "%s is not of this Hub: it names process %s (%s), the unit runs process %s" % (path, info.get("pid"), info.get("mode"), pid)
    p = info.get("platform") or {}
    if p.get("commit") in (None, "", "unknown"):
        return None, "the Hub does not know its version (no git, or a version from before it was noted)"
    if p.get("dirty"):
        return None, "the Hub was started from %s with files that were changed and not committed (%s): that commit alone is not what runs" % (p["commit"], p.get("describe"))
    return p["commit"], None


def ask(path, pid_of, wait=0.0, clock=time.monotonic, sleep=time.sleep):
    end = clock() + wait
    while True:
        commit, why = running(path, pid_of())
        if commit or clock() >= end:
            return commit, why
        sleep(0.2)


def main(argv=None):
    p = argparse.ArgumentParser(prog="running_version.py", description=__doc__.split("\n")[0])
    p.add_argument("unit", help="the user unit of the Live Hub")
    p.add_argument("--state-dir", type=Path, default=None, metavar="DIR", help="its state folder (default: as for `weave hub --production`)")
    p.add_argument("--wait", type=float, default=0.0, metavar="SECONDS", help="how long it may take to come up")
    a = p.parse_args(argv)
    try:
        commit, why = ask((a.state_dir or default_state_dir()) / HUB_FILE, lambda: main_pid(a.unit), a.wait)
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        commit, why = None, str(e)
    if commit is None:
        print("not certain: " + why, file=sys.stderr)
        return 1
    print(commit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
