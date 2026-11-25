#!/usr/bin/env python3
"""One-time move of the apps' old single simulator target to the per-app simulator choice.

Before, an app had one `target` (all / epaper / c6) in `<app>/.vibe/meta.json`, chosen when it was created and never changeable, and the
workbench's simulated environment was two fixed boards. Now the choice is `sims`, a list of model ids (vibe/sims.py, Store.sims). This script turns each
old `target` into its models, adds the models of the physical devices the app is installed on right now (taken from the live Hub's state file, read only; a device
the app does not fit is left out), writes `sims` and removes `target`. An app that has `sims` already is not touched, so it can be run again.

  migrate_vibe_targets.py [--workspace DIR] [--state-dir DIR] [--dry-run]

Default workspace: the `workspace` setting. Default state folder: $EDGEWEAVE_STATE_DIR, else ~/.local/state/edgeweave. The state folder is only read.
Apps without an old `target` are not touched here: their simulators are chosen (and kept) the first time they are opened.
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import sdk_path  # noqa: E402,F401

# What the old target words meant (the two boards the workbench used to simulate), by model id.
LEGACY = {"epaper": ["waveshare-esp32-s3-epaper-1.54g"], "c6": ["waveshare-esp32-c6-touch-lcd-1.83"]}
LEGACY["all"] = LEGACY["epaper"] + LEGACY["c6"]


def installed_boards(state_file, app):
    """The model ids of the physical devices `app` is installed on (state file of the live Hub); [] when there is no state or no install."""
    try:
        st = json.loads(Path(state_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rec = (st.get("deployments") or {}).get(app)
    if not rec or rec.get("state") == "stopped":
        return []
    nodes = st.get("nodes") or {}
    return [nodes[t]["board"] for t in rec.get("targets", []) if t in nodes and nodes[t].get("kind") == "device" and nodes[t].get("board")]


def migrate(workspace, state_file, dry_run=False, say=print):
    """Returns {app: [model ids]} of the apps that were (or, with dry_run, would be) changed."""
    from hub.apphost import AppError, load_app
    from vibe import sims, store
    models = sims.models()
    host = sims.host_caps()
    done = {}
    for d in sorted(Path(workspace).iterdir()) if Path(workspace).is_dir() else []:
        st = store.Store(workspace, d.name) if store.NAME_RE.match(d.name) else None
        if st is None or not st.exists() or st.sims is not None or "target" not in st.meta:
            continue
        ids = list(LEGACY.get(st.meta["target"], LEGACY["all"]))
        try:
            spec = load_app(d)
        except (AppError, OSError) as e:
            say("%s: app.toml cannot be read (%s); only the old target is converted" % (d.name, e))
            spec = None
        by_id = {m["id"]: m for m in models}
        for b in installed_boards(state_file, d.name):
            if b in by_id and b not in ids and (spec is None or sims.fit(spec, by_id[b], host)[0]):
                ids.append(b)
        ids = [i for i in ids if i in by_id]
        done[d.name] = ids
        say("%s: %s -> %s" % (d.name, st.meta["target"], ", ".join(ids) or "(nothing)"))
        if not dry_run:
            st.save_sims(ids)
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    import plugins
    ws = Path(a.workspace) if a.workspace else plugins.workspace_dir()
    state = Path(a.state_dir or os.environ.get("EDGEWEAVE_STATE_DIR") or "~/.local/state/edgeweave").expanduser() / "state.json"
    done = migrate(ws, state, a.dry_run)
    print("%d app(s) %s" % (len(done), "would change" if a.dry_run else "changed"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
