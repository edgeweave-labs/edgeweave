#!/usr/bin/env python3
"""Outsider-route check: what a first-time visitor trips over.

1. Every relative link in the documents resolves (check_doc_links).
2. Every `https://github.com/edgeweave-labs/...` link answers 200: the main
   line keeps no link to a repository that is not public. Needs the network;
   `--offline` skips this part (the unit test runs offline).
3. Every documented `weave ...` command exists: the first word is a `weave`
   verb of cli/main.py (global options first are allowed), and where the
   verb takes subverbs (app, device, board, launch, vibe, config) the second
   word is one of them. `service`/`show`/`shot` take a board, a device
   or a file there, so any value is accepted (there is no `sim` verb: it only
   exists when a demo plugin is loaded, so documents must not teach it).

Exit 1 with the list when anything is wrong; quiet when all is well.
"""
import argparse
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import sdk_path  # noqa: E402,F401  (the SDK is the submodule deps/edgeweave-sdk)
import check_doc_links as L  # noqa: E402

SKIP_DIRS = {"deps", "build", "out", ".git", "__pycache__", "node_modules"}
ABS = re.compile(r"https://github\.com/edgeweave-labs/[A-Za-z0-9_.-]+(?:\.git|/[^)\s\"']*)?")
SPAN = re.compile(r"`([^`\n]*?weave\s+[^`\n]*?)`")
FENCE = re.compile(r"^\s*(```|~~~)")
GLOBAL_OPTS = {"--json", "--hub-file", "--version", "--help", "-h"}
# Verbs that take a fixed second word (introspected from cli/main.py); the
# rest take a board, a device, a file, or free words, so any value goes.
FIXED_SUBS = {"app", "device", "board", "launch", "vibe", "config"}


def doc_files():
    for base in ("docs", ".agents"):
        d = ROOT / base
        if d.is_dir():
            yield from sorted(d.rglob("*.md"))
    for name in ("README.md", "README.zh-TW.md", "AGENTS.md", "CONTRIBUTING.md"):
        p = ROOT / name
        if p.is_file():
            yield p


def command_problems():
    """Documented `weave` invocations whose verb chain the CLI refuses."""
    from cli.main import parser
    import argparse as ap_mod

    def subs(a):
        for x in a._actions:
            if isinstance(x, ap_mod._SubParsersAction):
                return x.choices
        return {}

    top = subs(parser(()))
    out = []
    for p in doc_files():
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        fence = False
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if FENCE.match(line):
                fence = not fence
                continue
            spans = [m.group(1) for m in SPAN.finditer(line)]
            if fence and line.strip().split():
                first = line.strip().split()[0].lstrip("$")
                if first in ("weave", "bin/weave"):
                    spans.append(line.strip().lstrip("$"))
            for s in spans:
                body = s.split("weave", 1)[1]
                toks = []
                for t in body.strip().split():
                    if t.startswith(("<", "(", "[", "{", "$", "#")) or t in ("|", "...", "…", "or"):
                        break
                    toks.append(t.rstrip(",;:.!"))
                toks = [t for t in toks if t not in ("bin/weave",)]
                while toks and toks[0].startswith("-"):
                    if toks[0] not in GLOBAL_OPTS and not any(
                        toks[0].startswith(g + "=") for g in GLOBAL_OPTS
                    ):
                        out.append("%s:%d: no such global option: %s (in %r)" % (rel, n, toks[0], s.strip()))
                        toks = []
                        break
                    val = toks.pop(0)
                    if val in ("--hub-file",) and toks and not toks[0].startswith("-"):
                        toks.pop(0)
                if not toks:
                    continue
                v1 = toks[0]
                if v1 not in top:
                    out.append("%s:%d: no such command: `weave %s` (in %r)" % (rel, n, v1, s.strip()))
                    continue
                if len(toks) > 1 and v1 in FIXED_SUBS:
                    v2 = toks[1].split("=")[0]
                    if (
                        not v2.startswith(("-", "<", "["))
                        and re.fullmatch(r"[a-z][a-z0-9-]*", v2)
                        and "/" not in v2
                        and "." not in v2
                        and v2 not in subs(top[v1])
                    ):
                        out.append(
                            "%s:%d: no such command: `weave %s %s` (in %r)"
                            % (rel, n, v1, v2, s.strip())
                        )
    return out


def absolute_link_problems(timeout=20):
    """Every github.com/edgeweave-labs link must answer 200."""
    urls = {}
    for p in doc_files():
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        fence = False
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if FENCE.match(line):
                fence = not fence
                continue
            if fence:
                continue
            for m in ABS.finditer(re.sub(r"`[^`\n]*`", "", line)):
                urls.setdefault(m.group(0), []).append("%s:%d" % (rel, n))
    out = []
    for url, places in sorted(urls.items()):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "edgeweave-outsider-check"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status != 200:
                    out.append("%s: HTTP %s (%s)" % (url, r.status, ", ".join(places[:3])))
        except Exception as e:  # noqa: BLE001 - a dead link is the finding
            out.append("%s: %s (%s)" % (url, e, ", ".join(places[:3])))
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--offline", action="store_true", help="skip the network part (absolute links)")
    a = p.parse_args()
    problems = L.check(ROOT) + command_problems()
    if not a.offline:
        problems += absolute_link_problems()
    for x in problems:
        print(x)
    if problems:
        print("check-outsider-route: %d problem(s)" % len(problems))
        return 1
    print("check-outsider-route: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
