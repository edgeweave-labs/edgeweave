"""weave device ops <device>: what the owner's tools (the command line, the workbench) did to a device, newest last. Reads the record the Hub keeps (hub/opslog.py); no Hub connection, nothing is
touched on the device."""
import json

from cli import timeline
from cli.lang import T
from hub import opslog

LIMIT = 50


def known(state_dir, node):
    """Has this Hub ever had a device of that name: it is in the state file (also as removed), or it has records."""
    if opslog.path_of(state_dir, node).parent.is_dir():
        return True
    try:
        with open(state_dir / "state.json", encoding="utf-8") as f:
            st = json.load(f)
        return any(node in (st.get(k) or {}) for k in ("nodes", "removed_nodes"))
    except (OSError, ValueError, AttributeError):
        return False


def line(e):
    """One operation as one line: time, tool, what, with which arguments, how it ended."""
    a = e.get("args") or {}
    shown = a.get("shown") or {}
    hidden = [n for n in a.get("names") or [] if n not in shown and not any(k.startswith(n + ".") for k in shown)]
    args = ["%s=%s" % (k, json.dumps(v, ensure_ascii=False) if isinstance(v, (bool, type(None))) else v) for k, v in shown.items()] + ["%s=…" % n for n in hidden]
    how = T("cli.ops.ok") if e.get("ok") else T("cli.ops.failed" if e.get("ok") is False else "cli.ops.unknown", error=e.get("error") or "?")
    who = e.get("from") or "?"
    return "%s  %-9s  %s.%s(%s)  %s" % (timeline.fmt_time(e.get("at") or 0), who + (" (%s)" % e["by"] if e.get("by") and e["by"] != who else ""), e.get("cap"), e["method"], ", ".join(args), how)


def add_arguments(q):
    q.add_argument("node", metavar="device", help=T("cli.device.h26"))
    q.add_argument("--limit", type=int, default=LIMIT, metavar="N", help=T("cli.ops.h_limit", n=LIMIT))
    q.add_argument("--state-dir", default=None, help=T("cli.timeline.h07"))


def run(a, state_dir):
    from cli.report import die
    as_json = getattr(a, "json", False)
    if a.limit < 1:
        return die(T("cli.ops.bad_limit"), as_json, 2)
    if not known(state_dir, a.node):
        return die(T("cli.ops.no_device", node=a.node, dir=state_dir), as_json, 2)
    rows = opslog.read(state_dir, a.node)
    shown = rows[-a.limit:]
    if as_json:
        print(json.dumps({"ok": True, "node": a.node, "total": len(rows), "ops": shown}, ensure_ascii=False, indent=2))
    elif not rows:
        print(T("cli.ops.none", node=a.node))
    else:
        print(T("cli.ops.head", node=a.node, n=len(shown), total=len(rows)))
        print("\n".join(line(e) for e in shown))
    return 0
