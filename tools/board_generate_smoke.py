#!/usr/bin/env python3
"""Manual acceptance of AI model generation: run the REAL agent on one public board link, save the draft into a temporary models folder,
and print the result next to a reference model (default: the shipped model of the same board) field by field.

    tools/board_generate_smoke.py [URL] [--name NAME] [--compare boards/<id>.toml] [--keep]

It calls the agent of config/vibe.toml ([agent], [board_research]) and reads the web: it costs a little and needs the agent's sign-in.
It is not part of the test run. Nothing is written outside the temporary folder (printed at the end; removed unless --keep).
The comparison covers: chip, memory sizes, revision, every pin (GPIO by GPIO: the two files name and group pins differently), the screen's
fields, and the list of capabilities; each line says same / different / only in the draft / only in the reference. It also prints the draft's
todo list and conflicts, which explain what the draft left open on purpose.
"""
import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_URL = "https://wiki.seeedstudio.com/getting_started_with_reterminal_e1002/"
DEFAULT_NAME = "Seeed reTerminal E1002"
DEFAULT_COMPARE = ROOT / "tests" / "fixtures" / "boards" / "seeed-reterminal-e1002.toml"          # a real profile to compare a generated one with (the test fixture)


GROUP_ALIAS = {"buttons": "keys", "key": "keys", "i2c": "i2c0"}
NAME_ALIAS = {"sclk": "sck", "enable": "en", "user": "green"}


def pin_labels(data):
    """{GPIO number: [(group, name), ...]} for every pin whose value is a plain GPIO number (text values like "TCA9555 P0.3" are skipped)."""
    out = {}

    def walk(group, name, v):
        if isinstance(v, dict):
            for k, vv in v.items():
                walk(group, "%s.%s" % (name, k), vv)
        elif isinstance(v, int) and not isinstance(v, bool) and v >= 0 and name not in ("spi_hz",):
            out.setdefault(v, []).append((group, name))
    for g, vals in (data.get("pins") or {}).items():
        for k, v in (vals or {}).items():
            walk(g, k, v)
    return out


def norm(label):
    g, n = label
    return GROUP_ALIAS.get(g, g), NAME_ALIAS.get(n, n)


def other_fields(data):
    """Everything that is not a pin: chip, memory, revision, the screen's fields and the capability list."""
    out = {k: data[k] for k in ("chip", "flash_mb", "psram_mb", "revision") if k in data}
    out.update(screen_fields(data))
    for c in data.get("capability") or []:
        out["capability %s" % c.get("kind")] = out.get("capability %s" % c.get("kind"), 0) + 1
        if c.get("kind") == "input.button":
            out["button label %s" % c["id"]] = (c.get("spec") or {}).get("label")
    return out


def screen_fields(data):
    cap = next((c for c in data.get("capability") or [] if c.get("kind") == "display.scene"), None)
    return {"screen.%s" % k: v for k, v in (cap or {}).get("spec", {}).items() if k != "panel_rgb"}


def compare(draft, ref):
    """Rows (field, draft value, reference value, verdict). Pins are compared GPIO by GPIO (the two files group and name pins differently:
    sck/sclk, keys/buttons...); every other field by name. The draft's todo explains blanks: a field the draft left to confirm is not a miss."""
    todo = set(draft.get("todo") or [])
    rows = []
    da, db = pin_labels(draft), pin_labels(ref)
    for gpio in sorted(set(da) | set(db)):
        la, lb = da.get(gpio), db.get(gpio)
        txt = lambda l: ", ".join("%s.%s" % x for x in l) if l else "-"
        if la and lb:
            same = {norm(x) for x in la} & {norm(x) for x in lb}
            verdict = "same" if same else "same GPIO, different function name"
        else:
            verdict = "only in draft" if la else "only in reference"
        rows.append(("GPIO %d" % gpio, txt(la), txt(lb), verdict))
    fa, fb = other_fields(draft), other_fields(ref)
    for f in sorted(set(fa) | set(fb)):
        va, vb = fa.get(f), fb.get(f)
        mark = " (draft: to confirm)" if any(t == f or t.endswith("." + f.split(".", 1)[-1]) for t in todo if f in ("revision",) or f.startswith("screen.")) and False else ""
        if f in fa and f in fb:
            verdict = "same" if va == vb else "DIFFERENT"
        else:
            verdict = "only in draft" if f in fa else "only in reference"
        rows.append((f, va, vb, verdict))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", nargs="?", default=DEFAULT_URL)
    ap.add_argument("--name", default=DEFAULT_NAME)
    ap.add_argument("--compare", default=str(DEFAULT_COMPARE), help="the reference model to compare with ('' = none)")
    ap.add_argument("--keep", action="store_true", help="keep the temporary folder (the draft and the agent's work folder)")
    ap.add_argument("--json", metavar="FILE", help="also write the comparison as JSON")
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="ew-board-smoke-", dir="/var/tmp"))
    mine = tmp / "boards"
    os.environ["EDGEWEAVE_BOARDS_DIR"] = str(mine)
    from boardai import research
    t0 = time.time()

    def show(ev):
        print("  [%3ds] %s" % (ev["t"], {k: v for k, v in ev.items() if k not in ("t",)}), flush=True)
    r = research.Research(on_event=show, workroot=str(tmp), keep_work=True)
    print("agent: %s   model: %s   url: %s" % ((r.cfg["board_research"]["argv"] or r.cfg["agent"]["argv"])[0], r.cfg["board_research"]["model"], a.url), flush=True)
    res = asyncio.run(r.run(a.name, [a.url]))
    print("\nfinished in %d s, cost about US$ %s" % (time.time() - t0, res.get("cost_usd")))
    if not res["ok"]:
        print("FAILED:", json.dumps(res, ensure_ascii=False, indent=1))
        print("temporary folder:", tmp)
        return 1
    print("saved draft:", res["path"])
    print("revision: %r (uncertain: %s); %d of %d fields have a source; %d to confirm; %d conflicts; render check: %s" % (
        res["revision"], res["revision_uncertain"], res["sourced"], res["fields"], res["todo_count"], res["conflicts"], res["render"]["status"]))
    print("documents read (%d):" % len(res["docs"]))
    for d in res["docs"]:
        print("  -", d)
    draft = tomllib.loads(Path(res["path"]).read_text(encoding="utf-8"))
    print("\ntodo:", draft.get("todo"))
    for c in draft.get("conflicts") or []:
        print("conflict on %s:" % c["field"])
        for cl in c["claims"]:
            print("   - %s (%s): %s" % (cl.get("doc"), cl.get("where", ""), cl["says"]))
    rows = []
    if a.compare:
        ref = tomllib.loads(Path(a.compare).read_text(encoding="utf-8"))
        rows = compare(draft, ref)
        print("\nfield-by-field against %s" % a.compare)
        print("%-34s %-30s %-30s %s" % ("field", "draft", "reference", ""))
        show = lambda v: "-" if v is None else (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
        for f, va, vb, v in rows:
            print("%-34s %-30s %-30s %s" % (f[:34], show(va)[:30], show(vb)[:30], v))
        n = {}
        for *_, v in rows:
            n[v] = n.get(v, 0) + 1
        print("\ncounts:", n)
    if a.json:
        Path(a.json).write_text(json.dumps({"result": {k: v for k, v in res.items() if k != "render"}, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.keep:
        print("kept:", tmp, "(the draft is %s; the agent's work folder is %s)" % (res["path"], res.get("work")))
    else:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
