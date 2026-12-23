#!/usr/bin/env python3
"""Run the example apps on a throw-away stack with no plugin: a production Hub (random port, own state dir under /var/tmp), a host service node and
simulated screens (all answering from fixtures), deploy comfort, layout-demo and photo-example, read each screen back, and stop everything started.

Usage: python3 -m tests.verify_examples [--keep-out DIR]      Exit code 0 only when every example deployed, drew something and nothing was left running.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]
SCREEN = "sim-spectra6-800x480"          # awake (no deep sleep), accepts images, six colours
EXAMPLES = ["comfort", "layout-demo", "photo-example"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-out", default=None)
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="edgeweave-examples-verify-", dir="/var/tmp"))
    state, hubfile = tmp / "state", tmp / "state" / "hub.json"
    env = {**os.environ, "EDGEWEAVE_PLUGINS": "", "EDGEWEAVE_CONFIG": str(tmp / "no-config.toml"), "EDGEWEAVE_WORKSPACE": str(tmp / "ws" / "apps"),
           "EDGEWEAVE_HOST_ACTIONS_CONFIG": str(tmp / "none.toml"), "EDGEWEAVE_HA_CONFIG": str(tmp / "none.toml"), "EDGEWEAVE_HA_ENV": str(tmp / "none.env"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    procs, failures = [], []

    def run(*args, timeout=120):
        return subprocess.run(WEAVE + list(args), capture_output=True, text=True, env=env, cwd=ROOT, timeout=timeout)

    def spawn(*args, log, program=WEAVE):
        p = subprocess.Popen(program + list(args), stdout=open(log, "w"), stderr=subprocess.STDOUT, env=env, cwd=ROOT, start_new_session=True)
        procs.append(p)

    def fail(msg):
        failures.append(msg)
        print("FAIL:", msg)

    def js(r):
        return json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}

    try:
        info = js(run("--json", "plugins"))
        print("plugins loaded: %s, rejected: %s" % (info.get("loaded"), info.get("rejected")))
        if info.get("loaded") or info.get("rejected"):
            fail("expected no plugin")
        print("app sources:", [(s["kind"], s["dir"]) for s in info.get("app_sources", [])])
        spawn("--hub-file", str(hubfile), "hub", "--production", "--port", "0", "--state-dir", str(state), log=tmp / "hub.log")
        for _ in range(100):
            if hubfile.exists():
                break
            time.sleep(0.2)
        else:
            raise SystemExit("the throw-away Hub did not start; see %s" % (tmp / "hub.log"))
        spawn("--hub-file", str(hubfile), "service", "host-services", "--name", "host", "--sandbox", log=tmp / "host.log")
        nodes = {}
        for app in EXAMPLES:
            nodes[app] = "n-" + app
            spawn(str(hubfile), SCREEN, nodes[app], log=tmp / (nodes[app] + ".log"), program=[sys.executable, "-m", "tests.device_process"])
        for _ in range(100):
            r = run("--json", "--hub-file", str(hubfile), "pool")
            if r.returncode == 0 and len(js(r)["directory"]["nodes"]) >= len(EXAMPLES) + 1:
                break
            time.sleep(0.3)
        outdir = Path(a.keep_out) if a.keep_out else tmp / "png"
        outdir.mkdir(parents=True, exist_ok=True)
        st = js(run("--json", "deploy", "status", "--state-dir", str(state)))
        listed = {x["id"]: x.get("source", {}).get("kind") for x in st.get("available", [])}
        print("available apps (source):", listed)
        for app in EXAMPLES:
            if listed.get(app) != "example":
                fail("%s is not listed as an example" % app)
        for app, node in nodes.items():
            d = js(run("--json", "deploy", app, "--to", node, "--state-dir", str(state), "--wait", "30", timeout=180))
            dep = d.get("deployment") or {}
            print("deploy %-14s -> state=%s" % (app, dep.get("state")))
            if not d.get("ok") or dep.get("state") != "running":
                fail("deploy %s: %s" % (app, d.get("reasons")))
                continue
            png = outdir / (app + ".png")
            run("--json", "--hub-file", str(hubfile), "shot", node, "-o", str(png))
            colours = 0
            if png.exists():
                from PIL import Image
                with Image.open(png) as im:
                    colours = len(im.convert("RGB").getcolors(maxcolors=1 << 20) or [])
            print("shot   %-14s distinct colours=%d" % (app, colours))
            if colours < 2:
                fail("%s: blank screen" % app)
    finally:
        for p in procs:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        for p in procs:
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
        if any(p.poll() is None for p in procs):
            failures.append("processes left")
        if a.keep_out is None:
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print("logs and state left in", tmp)
    print("RESULT:", "FAIL" if failures else "OK")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
