#!/bin/sh
# The Python that make and bin/weave use: a virtualenv inside the checkout.
#
# Single source: the README tells a newcomer to run this file, and
# .github/workflows/outsider-route.yml runs the same file. No sudo, no
# activation: run it once as the user who will run make, then forget it.
# The system python3 is never touched and never used.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if command -v python3.13 >/dev/null 2>&1; then
  PYBIN=python3.13
else
  PYBIN=python3
fi
"$PYBIN" -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/pip" install pillow
"$ROOT/.venv/bin/python" --version
