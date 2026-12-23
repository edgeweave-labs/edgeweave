"""Apps whose start a test controls: weave-rt behind a gate.

`GatedRuntime` is a runtime for ProdEnv(rt_path=...): a small script that waits at the gate of the app it is told to run and then becomes the real weave-rt. While the gate is closed
the app is what it is on a busy computer: the process is there and main.lua has not run yet. Nothing here waits for a time to pass; the test opens the gate when it has seen what it wants
to see. An app without a gate starts as usual.
"""
import os
import shutil
import tempfile
from pathlib import Path

from tests.support import ROOT

SCRIPT = """#!/bin/sh
# $1 is <state>/versions/<app>/<sha>/main.lua
app=$(basename "$(dirname "$(dirname "$1")")")
gate="%(dir)s/$app"
if [ -p "$gate" ]; then
  read -r word < "$gate"
  if [ "$word" = die ]; then echo "killed at the gate" >&2; exit 9; fi
fi
exec "%(rt)s" "$@"
"""


class GatedRuntime:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-gate-", dir="/var/tmp"))
        self.path = self.dir / "weave-rt.sh"
        self.path.write_text(SCRIPT % {"dir": self.dir, "rt": ROOT / "build" / "weave-rt"}, encoding="utf-8")
        self.path.chmod(0o755)
        self._fds = {}

    def close_gate(self, app):
        """From now on every start of `app` waits until open_gate or die is called once for it."""
        os.mkfifo(self.dir / app)
        self._fds[app] = os.open(self.dir / app, os.O_RDWR)        # both ends: neither this test nor the script waits for the other to open it

    def _say(self, app, word):
        os.write(self._fds[app], word + b"\n")

    def open_gate(self, app):
        """Lets one start of `app` through (also one that has not come to the gate yet)."""
        self._say(app, b"go")

    def die(self, app):
        """One start of `app` ends at the gate, as a process that crashes before it ran a line of the app."""
        self._say(app, b"die")

    def remove(self):
        for fd in self._fds.values():
            os.close(fd)
        shutil.rmtree(self.dir, ignore_errors=True)
