#!/usr/bin/env python3
"""Did every service come back? For the script (or the person) that updates the platform under a running Hub.

    tools/service_check.py before FILE      write down which services run; warn about enabled ones that do not
    tools/service_check.py after FILE       exit code 1 when one of them does not run now, or does not stay up

A list of services in an update script goes stale: a service that was added later is stopped together with the Hub and nobody starts it again. So nothing is listed here: what ran
before is what has to run after. It only asks systemd (`list-units`, `show`); it starts and stops nothing.
"""
import argparse
import json
import subprocess
import sys
import time

UNITS = ("weave-*", "edgeweave-*")
UP = ("active", "activating", "reloading")
PROPS = ("ActiveState", "SubState", "Result", "ExecMainStatus", "MainPID", "NRestarts", "UnitFileState")


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, check=True).stdout


def look(names, ctl=systemctl):
    """{unit: {property: value}} as systemd sees it now."""
    out = {}
    for n in names:
        rows = dict(line.split("=", 1) for line in ctl("show", n, *("--property=" + p for p in PROPS)).splitlines() if "=" in line)
        out[n] = {p: rows.get(p, "") for p in PROPS}
    return out


def services(patterns, ctl=systemctl):
    """The services that systemd has loaded or that are installed, by name."""
    pats = [p if p.endswith(".service") else p + ".service" for p in patterns]
    names = {line.split()[0] for cmd in (("list-units", "--all"), ("list-unit-files",)) for line in ctl(*cmd, "--type=service", "--plain", "--no-legend", *pats).splitlines() if line.split()}
    return look(sorted(names), ctl)


def describe(name, s):
    return "%s: %s (%s), result %s, exit code %s" % (name, s["ActiveState"], s["SubState"], s["Result"], s["ExecMainStatus"])


def before(path, patterns, ctl=systemctl, say=print):
    seen = services(patterns, ctl)
    up = [n for n, s in seen.items() if s["ActiveState"] in UP]
    if not up:
        say("no service runs that matches %s" % " ".join(patterns))
        return 1
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"running": up}, f)
    say("running: " + ", ".join(up))
    for n, s in seen.items():
        if n not in up and s["UnitFileState"] == "enabled":
            say("WARNING enabled, but does not run already now: " + describe(n, s))
    return 0


def after(path, wait=30.0, steady=8.0, ctl=systemctl, say=print, clock=time.monotonic, sleep=time.sleep):
    """Each one has to be up within `wait` seconds, and then the same process has to live for `steady` seconds: a service that fails at start and is started again and again looks
    active most of the time."""
    with open(path, encoding="utf-8") as f:
        names = json.load(f)["running"]
    end = clock() + wait
    since = {}                                      # unit -> (its process, since when)
    while True:
        now, seen = clock(), look(names, ctl)
        for n, s in seen.items():
            pid = s["MainPID"] if s["ActiveState"] == "active" else None
            if n not in since or since[n][0] != pid:
                since[n] = (pid, now)
        bad = [n for n in names if since[n][0] is None]
        young = [n for n in names if n not in bad and now - since[n][1] < steady]
        if not bad and not young:
            say("all services that ran before run now: " + ", ".join(names))
            return 0
        if now >= end + (steady if not bad else 0):
            for n in bad:
                say("MISSING " + describe(n, seen[n]))
            for n in young:
                say("DOES NOT STAY UP " + describe(n, seen[n]) + ", started again %s times" % seen[n]["NRestarts"])
            return 1
        sleep(0.5)


def main(argv=None):
    p = argparse.ArgumentParser(prog="service_check.py", description=__doc__.split("\n")[0])
    p.add_argument("when", choices=("before", "after"))
    p.add_argument("file")
    p.add_argument("--units", nargs="+", default=list(UNITS), metavar="PATTERN", help="which user services (before; default: %s)" % " ".join(UNITS))
    p.add_argument("--wait", type=float, default=30.0, metavar="SECONDS", help="how long they may take to come up (after)")
    a = p.parse_args(argv)
    try:
        return before(a.file, a.units) if a.when == "before" else after(a.file, a.wait)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as e:
        print("cannot check: %s %s" % (e, (getattr(e, "stderr", "") or "").strip()), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
