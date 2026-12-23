#!/usr/bin/env python3
"""Dead-code audit guard: a public helper is not dead until the dependent repos say so.

Rule (added after a dead-code audit deleted a public helper of tools/ewfont.py on a
zero-call verdict that only grepped this repository, while a dependent device-product
repository's tests still called it): before removing any public definition, run this
tool for its name. It greps every dependent repository sitting next to this checkout —
the sibling folders whose names start with this project's prefix (the device-product,
home-layer and SDK repositories a maintainer keeps side by side) — plus any folder
given with --root. A hit outside this repository (including string literals and
getattr dispatch, which a word search sees) means the definition is still in use;
keep it, or remove the callers in the same change. This repository's own checkout is
never searched as a dependent: its own definition of the name is not a caller.

Usage:
  tools/check_deadcode_cross_repo.py SYMBOL [--dependent-root DIR]... [--root DIR]...

--dependent-root DIR looks for the sibling dependent repositories under DIR.
--root DIR searches DIR itself (repeatable, e.g. a worktree that does not sit next
to its siblings). Exits 1 when a reference is found, 0 when none is, 2 when no root
exists to search. `make check-deadcode-cross-repo SYMBOL=<name>` runs the
sibling-layout form (dependent repositories next to this checkout).
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_PREFIX = "edgeweave-"

_SKIP_DIRS = {".git", "build", "__pycache__", "node_modules", ".venv", "out"}
_SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".so", ".o", ".a", ".bin", ".ewf", ".pyc"}


def find_references(symbol, roots):
    """[(path, lineno, line)] for every word-boundary occurrence of symbol under roots (text files only)."""
    pat = re.compile(r"\b%s\b" % re.escape(symbol))
    hits = []
    for root in roots:
        for p in sorted(Path(root).rglob("*")):
            if any(part in _SKIP_DIRS for part in p.parts):
                continue
            if not p.is_file() or p.suffix.lower() in _SKIP_SUFFIXES:
                continue
            try:
                raw = p.read_bytes()
            except OSError:
                continue
            if b"\0" in raw:
                continue
            for i, line in enumerate(raw.decode("utf-8", errors="ignore").splitlines(), 1):
                if pat.search(line):
                    hits.append((p, i, line.strip()))
    return hits


def dependent_roots(bases):
    """Existing sibling checkouts under the given bases: folders named REPO_PREFIX*, minus this repository."""
    out = []
    for base in bases:
        base = Path(base)
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            if d.is_dir() and d.name.startswith(REPO_PREFIX) and d.resolve() != ROOT and d not in out:
                out.append(d)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("symbol", help="the public name proposed for removal")
    ap.add_argument("--root", action="append", default=[], help="repo folder to search (repeatable)")
    ap.add_argument("--dependent-root", action="append", default=[],
                    help="folder holding the sibling dependent repositories (repeatable)")
    a = ap.parse_args(argv)
    roots = [Path(r) for r in a.root] + dependent_roots(a.dependent_root)
    roots = [r for r in roots if r.is_dir()]
    if not roots:
        print("error: no dependent repository found to search (pass --root or --dependent-root)", file=sys.stderr)
        return 2
    hits = find_references(a.symbol, roots)
    for p, i, line in hits:
        print("%s:%d: %s" % (p, i, line))
    if hits:
        print("%s is still referenced outside this repository (%d hit(s)); do not remove it without removing the callers" % (a.symbol, len(hits)))
        return 1
    print("%s: no reference in %s" % (a.symbol, ", ".join(str(r) for r in roots)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
