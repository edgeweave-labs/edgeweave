#!/usr/bin/env python3
"""check-publish: what must hold before the platform repository is pushed to its public remote.

  1. Every submodule pin (gitlink) of the revision to publish is held by a branch of the submodule's url
     (.gitmodules of that revision); otherwise a clone of the published repository cannot check it out.
  2. Every commit the publish remote does not hold yet passes the identity and message rules of check_clean, and no
     line it adds is part of a login, a secret, a deny-list word or something that identifies one person's devices or
     pages, even when a later commit takes it out again. The committer must be the maintainer (an outsider's commit
     or the hosting page's merge button must never be pushed as-is).

Usage: tools/check_publish.py [--root DIR] [--rev REV] [--remote NAME] [--require-private]
Exit 1 when there is any problem, 0 otherwise.
"""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_clean  # noqa: E402


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)


def pins(root, rev):
    """[(path, sha)] of every gitlink of REV."""
    r = _git(root, "ls-tree", "-r", "-z", rev)
    out = []
    for rec in r.stdout.split("\0"):
        meta, _, path = rec.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[0] == "160000":
            out.append((path, parts[2]))
    return out


def submodule_urls(root, rev):
    """{path: url} from .gitmodules of REV."""
    r = _git(root, "config", "--blob", "%s:.gitmodules" % rev, "-z", "--list")
    names = {}
    for rec in r.stdout.split("\0"):
        key, _, val = rec.partition("\n")
        if key.startswith("submodule.") and "." in key[len("submodule."):]:
            name, _, field = key[len("submodule."):].rpartition(".")
            names.setdefault(name, {})[field] = val
    return {v["path"]: v["url"] for v in names.values() if "path" in v and "url" in v}


def check_pins(root, rev):
    found = pins(root, rev)
    if not found:
        return []
    urls = submodule_urls(root, rev)
    out = []
    for path, sha in found:
        url = urls.get(path)
        if not url:
            out.append("%s: pinned commit %s has no url in .gitmodules of %s" % (path, sha[:10], rev))
            continue
        with tempfile.TemporaryDirectory(prefix="ew-check-publish-") as td:
            if _git(td, "init", "-q", "--bare", td).returncode != 0:
                out.append("%s: cannot create a scratch repository to check %s" % (path, url))
                continue
            f = _git(td, "fetch", "-q", "--no-tags", url, "+refs/heads/*:refs/heads/*")
            if f.returncode != 0:
                out.append("%s: cannot read %s (%s)" % (path, url, (f.stderr.strip().splitlines() or ["fetch failed"])[-1]))
            elif _git(td, "cat-file", "-e", "%s^{commit}" % sha).returncode != 0:
                out.append("%s: pinned commit %s is not on any branch of %s" % (path, sha[:10], url))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=str(check_clean.ROOT))
    ap.add_argument("--rev", default="HEAD")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--require-private", action="store_true", help="fail when no deny list was loaded")
    a = ap.parse_args(argv)
    root = Path(a.root)
    try:
        files, _ = check_clean.configured_deny_files()
        deny, nlists = check_clean.load_deny(files)
        policy = check_clean.load_policy(root / "tools" / "check_clean.toml")
    except check_clean.DenyError as e:
        print("check-publish: %s" % e, file=sys.stderr)
        return 1
    if _git(root, "rev-parse", "--verify", "-q", "%s^{commit}" % a.rev).returncode != 0:
        print("check-publish: unknown revision %s" % a.rev, file=sys.stderr)
        return 1
    problems = check_pins(root, a.rev)
    problems += check_clean.check_commits(root, deny=deny, allowed_emails=policy["allowed_emails"],
                                          rev_list=[a.rev, "--not", "--remotes=%s" % a.remote],
                                          require_maintainer=True)
    problems += check_clean.check_added_lines(root, [a.rev, "--not", "--remotes=%s" % a.remote], deny)
    for p in problems:
        print(p)
    if nlists == 0:
        print("check-publish: WARNING: only generic rules ran (no private deny list loaded)", file=sys.stderr)
        if a.require_private:
            print("check-publish: --require-private: no deny list, failing", file=sys.stderr)
            return 1
    if problems:
        print("\ncheck-publish: %d problem(s)" % len(problems), file=sys.stderr)
        return 1
    print("check-publish: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
