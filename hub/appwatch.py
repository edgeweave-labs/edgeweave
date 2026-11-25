"""Watching the folder of an app: "save and it runs again". The signature of the files that change how an app runs, and how long a change must have been quiet.

The developer Hub (`HubControl`, `weave hub --app`) and the drafts of the live Hub (`hub/drafts.py`) use the same rule, so a file counts as part of an app
in one place only."""
import os

POLL = 0.4
QUIET = 0.25          # a change must be quiet this long before the app is restarted (editors often write twice)
SKIP_DIRS = {".vibe", ".git", "shots", "design", "fixtures", "tests"}      # the same ones as plugins/gitsource.EXCLUDE_DIRS: nothing an app loads


def signature(path):
    """The files of an app folder that affect how it runs: {relative path: (mtime_ns, size)}. app.toml and every .lua (modules in sub folders too)."""
    out = {}
    base = str(path)
    try:
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                if name.endswith(".lua") or (name == "app.toml" and root == base):
                    full = os.path.join(root, name)
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    out[os.path.relpath(full, base).replace(os.sep, "/")] = (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return out


def changed(new, old):
    """The names of the files that differ between two signatures."""
    old = old or {}
    return sorted(k for k in set(new) | set(old) if new.get(k) != old.get(k))
