"""weave device diagnose <device>: collect what is known about a device into one folder, to look at or to hand to somebody.

    <state>/nodes/<device>/diagnose/<time>-manual/      (or --out DIR)
      summary.md        its first line is the conclusion, one sentence made by the rules below (no model); then the timeline, the errors, the permissions, the operations, what could not be collected
      timeline.txt  health.txt  errors.txt               the full text of what the summary shows the end of
      trace.jsonl       the part of the Hub's trace that is about the device
      ops.jsonl         the end of the operations record
      device.log        the device's log buffer, when it is connected                    screen-<id>.png    its screens read back, when it is connected
      crash.json  trial-<key>.log  debug-<key>.log       the last abnormal reboot with its decoded crash, the logs of trial boots and debug sessions the Hub has stored

It only reads. Nothing is changed on the device: no debug mode, no hold on its sleep, no acknowledgement. A device that is offline or asleep is diagnosed from what the Hub has stored, and the summary says what
is missing. What asks the device is bounded by ONLINE_S altogether.
The parts are the ones the other commands use: cli/timeline.py, cli/health.py, cli/shot.py, `weave device log` (cli/device.py read_log), hub/debuglog.py, hub/triallog.py, hub/opslog.py.
Every text goes through cli/redact.py, and of the arguments and results of calls only names are written (hub/opslog.py): the Hub's own trace has them in full.
"""
import asyncio
import collections
import json
import os
import re
import time
from pathlib import Path

import contract
from cli import health, hubfile, ops, redact, shot, timeline
from cli.lang import T
from hub import debuglog, nodehealth, opslog, platformid, triallog
from hub.perms import DEVICE_CLASS, NAMED_APP, OWNER_ONLY

SINCE = "24h"
ONLINE_S = 45.0                # everything that waits for the Hub or the device, together
CALL_S = 15.0                  # one screen
LOG_LINES = 5000
TRACE_BYTES = 2 * 1024 * 1024  # the slice keeps the newest events
OPS_SHOWN = 200
SESSIONS = 5                   # stored logs of one kind
SUMMARY_LINES = 25             # of each list in the summary; the files have the rest
NOISE = ("deliver", "directory", "link_up")            # say nothing the publish, the manifest and the call do not say
LOG_ERROR = re.compile(r"^E \(|Guru Meditation|\bpanic\b|abort\(\)|assert failed|lastpanic", re.I)


class DiagnoseError(Exception):
    pass


class Bundle:
    """The folder: private, every text without secrets, and the list of what is in it and of what is not."""

    def __init__(self, folder, red):
        self.dir, self.red, self.files, self.missing = folder, red, [], []

    def write(self, name, text):
        fd = os.open(self.dir / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(self.red.text(text).rstrip("\n") + "\n")
        self.files.append(name)

    def write_json(self, name, obj):
        self.write(name, json.dumps(self.red.value(obj), ensure_ascii=False, indent=2))

    def lacks(self, what, why):
        self.missing.append((what, self.red.text(why)))


# ---------------------------------------------------------------- who

def read_state(state_dir):
    try:
        with open(state_dir / "state.json", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def stored_name(state_dir, st, ref):
    """The id of the device `ref` (its id, or the name shown to people) in what the Hub has stored; None when it is in none of it."""
    if ops.known(state_dir, ref) or ref in timeline.names_seen(timeline.trace_files(state_dir / "logs"), limit=50):
        return ref
    return next((n for n, r in (st.get("nodes") or {}).items() if isinstance(r, dict) and (r.get("label") or "").casefold() == ref.casefold()), None)


# ---------------------------------------------------------------- what only the connected device can tell

class Online:
    """What the device said. Filled in as the answers come, so that what was there when the time was up is kept."""

    def __init__(self):
        self.hub, self.node, self.log, self.shots, self.notes, self.stage = None, None, [], [], [], None


async def ask(o, hub_file, ref, name):
    from cli.device import LOG_MAX_LINES, DeviceError, read_log
    o.stage = "hub"
    o.hub = hubfile.read(hub_file)
    c = await hubfile.tool_client(o.hub)
    try:
        o.node = c.find_node(name or ref)
        if o.node is None:
            return
        for cap in shot.screens(o.node):
            o.stage = "screen"
            if "snapshot" not in cap.get("methods", ()):
                o.notes.append(("screen-%s.png" % cap["id"], T("cli.diag.no_snapshot")))
                continue
            try:
                o.shots.append((cap["id"], await shot.read_back(c, o.node, cap["id"], timeout=CALL_S)))
            except Exception as e:  # noqa: BLE001  one screen that does not answer leaves the rest to be read; the reason goes into the summary
                o.notes.append(("screen-%s.png" % cap["id"], str(e) or type(e).__name__))
    finally:
        await c.close()
    o.stage = "log"
    if not any(x["kind"] == "sys.log" for x in o.node["caps"]):
        o.notes.append(("device.log", T("cli.diag.no_log")))
        return
    try:
        await read_log(hub_file, o.node["name"], False, LOG_MAX_LINES, True, 0.2, o.log.append, lambda t: None, stop=lambda n: n >= LOG_LINES)
    except DeviceError as e:
        o.notes.append(("device.log", str(e)))


def ask_bounded(hub_file, ref, name, limit=ONLINE_S):
    """Online with whatever could be had within the limit."""
    o = Online()
    try:
        asyncio.run(asyncio.wait_for(ask(o, hub_file, ref, name), limit))
    except asyncio.TimeoutError:
        what = {"hub": T("cli.diag.what_online"), "screen": T("cli.diag.what_screen"), "log": "device.log"}[o.stage]
        o.notes.append((what, T("cli.diag.timeout", s=int(limit))))
    except hubfile.NoHub:
        o.notes.append((T("cli.diag.what_online"), T("cli.diag.no_hub", file=hub_file)))
    except (ConnectionError, OSError) as e:
        o.hub = None
        o.notes.append((T("cli.diag.what_online"), str(e) or type(e).__name__))
    return o


# ---------------------------------------------------------------- the trace, without the contents of calls

def harvest(events, red):
    """The Hub's trace has the arguments of calls in full, a Wi-Fi password among them: learn those values, so that they are taken out of every other file as well."""
    for _, e in events:
        if e.get("ev") == "rpc_request" and isinstance(e.get("args"), dict):
            red.add(redact.secrets_in(e["args"]))


def reduce_events(events, node):
    """[(at, event)] as they may be written: the arguments of a call by hub/opslog.py's rule, of its result the names, errors without the values that came in."""
    kinds, sent, out = {}, {}, []
    methods = contract.load()["capabilities"]
    for at, e in events:
        ev = e.get("ev")
        if ev in NOISE:
            continue
        e = {k: v for k, v in e.items() if k != "n"}
        if ev == "manifest" and e.get("name") == node:
            kinds = {c["id"]: c["kind"] for c in e.get("caps") or [] if isinstance(c, dict) and "kind" in c}
            e["caps"] = sorted(kinds.values())
        elif ev in ("rpc_request", "rpc_reply"):
            args = e.pop("args", None)
            if ev == "rpc_request" and args is not None:
                kind = kinds.get(e.get("cap")) if e.get("target") == node else None
                spec = ((methods.get(kind) or {}).get("methods", {}).get(e.get("method")) or {}).get("args") or {}
                e["args"] = opslog.summarize(kind, spec if kind else dict.fromkeys(args, ""), args)
                sent[e.get("hub_rpc")] = args
            if e.get("error"):
                e["error"] = opslog.clean_error(e["error"], sent.get(e.get("hub_rpc")) or {}, {}, (node,))
            if isinstance(e.get("result"), dict):
                e["result"] = {"names": sorted(e["result"])}
        out.append((at, e))
    return out


def error_of(e):
    """(rule, sentence) when an event is an error, else None. rule: `denied` a permission, `away` the device was not there, `error` everything else."""
    ev, err = e.get("ev"), e.get("error")
    if ev == "perm" and e.get("decision") == "deny":
        return "denied", T("cli.diag.err_perm", who=e.get("subject"), cap=e.get("cap"), action=e.get("action"), category=e.get("category"), mode=e.get("mode"))
    if ev in ("rpc_request", "rpc_reply") and err:
        if str(err).startswith(("denied:", "ask:", "not_bound:", "permission_denied:")):
            return None                                               # the decision itself is in the trace, one event before
        return "away" if str(err).startswith("offline") else "error", "%s → %s %s.%s: %s" % (e.get("caller"), e.get("target"), e.get("cap"), e.get("method"), err)
    if ev == "app_error":
        return "error", "%s (%s): %s" % (e.get("app"), e.get("where"), e.get("msg"))
    if ev in ("cap_rejected", "manifest_rejected", "rpc_rejected", "protocol_error", "bind_failed") or (ev == "publish" and e.get("status") == "REJECTED"):
        return "error", "%s: %s" % (ev, e.get("reason") or e.get("detail") or e.get("why") or "")
    return None


def errors_in(events):
    """The errors of the period, the same ones counted together, most frequent first: [{rule, text, count, first, last}]."""
    rows = {}
    for at, e in events:
        got = error_of(e)
        if got:
            r = rows.setdefault(got, {"rule": got[0], "text": got[1], "count": 0, "first": at, "last": at})
            r["count"], r["last"] = r["count"] + 1, at
    return sorted(rows.values(), key=lambda r: (-r["count"], -r["last"]))


def error_line(r):
    return T("cli.diag.err_line", n=r["count"], last=timeline.fmt_time(r["last"]), text=r["text"])


# ---------------------------------------------------------------- permissions

def permissions(st, node, events):
    """For each app on the device: the classes approved when it was installed, what the device said it allows when it last bound the app, and what the Hub refused in the period. The answers themselves are settings
    of the device and are not read."""
    rec = (st.get("device_apps") or {}).get(node) or {}
    out = {a: {"approved": sorted(v or []), "device": None, "denied": {}} for a, v in (rec.get("approved") or {}).items()}
    row = lambda app: out.setdefault(app, {"approved": None, "device": None, "denied": {}})  # noqa: E731
    for _, e in events:
        if e.get("ev") == "app_bound" and e.get("node") == node:
            row(e.get("app"))["device"] = dict(e.get("perms") or {})
        elif e.get("ev") == "perm" and e.get("decision") == "deny":
            m = re.fullmatch(r"app:(.+)@%s" % re.escape(node), str(e.get("subject")))
            if m:
                cls = e["mode"] if e.get("mode") in (OWNER_ONLY, NAMED_APP) else DEVICE_CLASS.get(e.get("category"), e.get("category"))      # not a matter of the answers given for the class
                d = row(m.group(1))["denied"]
                d[cls] = d.get(cls, 0) + 1
    return out


def permission_lines(perms):
    out = []
    for app, p in sorted(perms.items()):
        words = lambda d: ", ".join("%s=%s" % kv for kv in sorted(d.items()))  # noqa: E731
        out.append(T("cli.diag.perm_line", app=app, approved=T("cli.diag.not_known") if p["approved"] is None else ", ".join(p["approved"]) or T("cli.none"),
                     device=T("cli.diag.not_known") if p["device"] is None else words(p["device"]) or T("cli.none"), denied=words(p["denied"]) or T("cli.none")))
        for cls in sorted(p["denied"]):
            if cls in (p["approved"] or ()):
                out.append("  " + T("cli.diag.perm_differs", cls=cls))
    return out


# ---------------------------------------------------------------- the conclusion

def conclude(node, h, ota, errors, log_errors, tl, online, since):
    """(rule, one sentence): the first rule that applies, from the gravest to the harmless."""
    la = (h or {}).get("last_abnormal")
    if la:
        return "abnormal_reboot", T("cli.diag.c_abnormal", node=node, n=h["abnormal"], when=timeline.fmt_time(la["at"]), why=la["conclusion"] or health.reason_text(la["reset"]))
    if ota:
        return "firmware_rejected", T("cli.diag.c_ota", node=node, why=ota)
    for rule, key in (("denied", "cli.diag.c_denied"), ("error", "cli.diag.c_error")):
        r = next((r for r in errors if r["rule"] == rule), None)
        if r:
            return {"denied": "permission_denied", "error": "errors"}[rule], T(key, node=node, n=r["count"], text=r["text"])
    if h and h["checkins"] and h.get("sync_failures"):
        return "sync_failed", T("cli.diag.c_sync", node=node, why=health.fail_causes(h["sync_failures"]["window"]["causes"]))
    if not online and h and not h["checkins"]:
        return "not_seen", T("cli.diag.c_not_seen", node=node, since=timeline.fmt_time(since), last=timeline.fmt_time(h["last_seen"]))
    gap = next((g for g in (tl or {}).get("gaps", ()) if not g["ended"]), None)
    if not online and gap:
        return "silent", T("cli.diag.c_silent", node=node, last=timeline.fmt_time(gap["from"]), expected=timeline.fmt_span(gap["expected_s"]))
    if log_errors:
        return "log_errors", T("cli.diag.c_log", node=node, n=len(log_errors), text=log_errors[-1])
    if h is None:
        return "no_data", T("cli.diag.c_no_data", node=node)
    return "nothing_found", T("cli.diag.c_nothing", node=node, since=timeline.fmt_time(since))


# ---------------------------------------------------------------- put together

def stored_logs(b, kind, rows, read, since):
    """Copy the logs the Hub has stored for the period, or the latest one before it. Returns their summary lines."""
    rows = [r for r in rows if r.get("at", 0) >= since][-SESSIONS:] or rows[-1:]
    out = []
    for r in rows:
        lines = read(r["key"])
        name = "%s-%s.log" % (kind, re.sub(r"[^A-Za-z0-9._-]", "_", r["key"]))
        if lines is None:
            b.lacks(name, T("cli.diag.log_gone"))
            continue
        b.write(name, "\n".join(lines))
        out.append("%s  %s" % (timeline.fmt_time(r["at"]), name))
    if not rows:
        b.lacks("%s-*.log" % kind, T("cli.diag.none_stored"))
    return out


def section(title, lines, more=None):
    out = ["", "## " + title, ""]
    if not lines:
        return out + [T("cli.none")]
    shown = lines[-SUMMARY_LINES:]
    if len(lines) > len(shown):
        out.append(T("cli.diag.cut", n=len(shown), total=len(lines), file=more))
        out.append("")
    return out + ["```"] + shown + ["```"]


def collect(state_dir, hub_file, ref, since, out=None, now=None, secrets_dir=None):
    """Make the bundle. Returns {"node", "dir", "rule", "conclusion", "files", "missing", "online"}; DiagnoseError when nobody knows the device or the folder cannot be used."""
    import plugins
    state_dir, now = Path(state_dir), time.time() if now is None else now
    if out is not None and Path(out).exists() and (not Path(out).is_dir() or any(Path(out).iterdir())):
        raise DiagnoseError(T("cli.diag.out_used", dir=out))
    st = read_state(state_dir)
    name = stored_name(state_dir, st, ref)
    o = ask_bounded(hub_file, ref, name)
    node = o.node["name"] if o.node else name
    if node is None:
        raise DiagnoseError(T("cli.ops.no_device", node=ref, dir=state_dir))

    values, unread = redact.known(state_dir, secrets_dir or plugins.secrets_dir())
    red = redact.Redactor(values)
    red.add(redact.secrets_in(o.hub or {}))
    folder = Path(out) if out is not None else make_folder(opslog.path_of(state_dir, node).parent / "diagnose", now)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    b = Bundle(folder, red)
    for u in unread:
        b.lacks(T("cli.diag.what_secrets"), u)

    files = timeline.trace_files(state_dir / "logs")
    apps = [a for a, r in (st.get("deployments") or {}).items() if node in (r.get("targets") or ())]
    raw = list(timeline.device_events(files, node, since, now, apps))
    harvest(raw, red)
    events = reduce_events(raw, node)
    write_trace(b, events)

    tl = h = None
    try:
        tl = timeline.build(state_dir / "logs", node, since, now, None, now)
        b.write("timeline.txt", "\n".join(timeline.render(tl)))
    except timeline.TimelineError as e:
        b.lacks("timeline.txt", str(e))
    try:
        h = health.build(state_dir, node, since, now)
        b.write("health.txt", "\n".join(health.render(h)))
    except health.HealthError as e:
        b.lacks("health.txt", str(e))

    resets = nodehealth.read_resets(state_dir, node)
    if resets:
        b.write_json("crash.json", resets[-1])
    else:
        b.lacks("crash.json", T("cli.diag.none_stored"))
    logs = ["%s  crash.json" % timeline.fmt_time(resets[-1].get("at") or 0)] if resets else []
    logs += stored_logs(b, "trial", triallog.read_trials(state_dir, node), lambda k: triallog.read_log(state_dir, node, k), since)
    logs += stored_logs(b, "debug", debuglog.read_sessions(state_dir, node), lambda k: debuglog.read_log(state_dir, node, k), since)

    rows = opslog.read(state_dir, node)
    if rows:
        b.write("ops.jsonl", "\n".join(json.dumps(red.value(r), ensure_ascii=False) for r in rows[-OPS_SHOWN:]))
    else:
        b.lacks("ops.jsonl", T("cli.diag.none_stored"))

    if o.log:
        b.write("device.log", "\n".join(o.log))
    for cap, s in o.shots:
        png = "screen-%s.png" % re.sub(r"[^A-Za-z0-9._-]", "_", cap)
        ev = shot.save(s, o.node, folder / png)
        os.chmod(folder / png, 0o600)
        b.files.append(png)
        if not (ev["same_device"] and ev["sha256_verified"]):
            b.lacks(png, T("cli.shot.hash" if ev["same_device"] else "cli.shot.identity"))
    for what, why in o.notes:
        b.lacks(what, why)
    if o.hub is not None and o.node is None and not o.notes:
        b.lacks(T("cli.diag.what_online"), T("cli.diag.not_connected"))

    errors = errors_in(events)
    log_errors = [t for t in o.log if LOG_ERROR.search(t)]
    err_lines = [error_line(r) for r in reversed(errors)] + ["device.log: " + t for t in log_errors]        # the most frequent one last: the summary shows the end of a list
    if err_lines:
        b.write("errors.txt", "\n".join(err_lines))
    ota = health.ota_status(state_dir, node)
    ota = health.ota_failure(state_dir, ota)["sentence"] if ota.get("state") == "rejected" and (ota.get("at") or 0) >= since else None
    rule, sentence = conclude(node, h, ota, errors, log_errors, tl, o.node is not None, since)

    info = (st.get("nodes") or {}).get(node) or {}
    fw = info.get("firmware") if isinstance(info.get("firmware"), dict) else {}
    text = [" ".join(sentence.split()), "", "# " + T("cli.diag.title", node=node), "",
            T("cli.diag.about", board=(o.node or {}).get("board") or info.get("board") or "?", firmware=fw.get("version") or "?",
              state=T("cli.diag.connected" if o.node else "cli.diag.away"), since=timeline.fmt_time(since), until=timeline.fmt_time(now)),
            T("cli.diag.platform", tool=platformid.identity()["describe"], hub=((o.hub or {}).get("platform") or {}).get("describe") or T("cli.diag.not_known")),
            T("cli.diag.rules")]
    text += section(T("cli.diag.s_timeline"), timeline.render(tl) if tl else [], "timeline.txt")
    text += section(T("cli.diag.s_health"), health.render(h) if h else [], "health.txt")
    text += section(T("cli.diag.s_errors"), err_lines, "errors.txt")
    text += section(T("cli.diag.s_perms"), permission_lines(permissions(st, node, events)), "trace.jsonl") + ["", T("cli.diag.perm_note")]
    text += section(T("cli.diag.s_ops"), [ops.line(r) for r in rows[-OPS_SHOWN:]], "ops.jsonl")
    if logs:
        text += section(T("cli.diag.s_logs"), logs, "")
    text += ["", "## " + T("cli.diag.s_missing"), ""] + (["- %s: %s" % m for m in b.missing] or [T("cli.none")])
    b.write("summary.md", "\n".join(text))
    return {"node": node, "dir": str(folder), "rule": rule, "conclusion": red.text(text[0]), "online": o.node is not None, "since": since, "until": now,
            "files": sorted(b.files), "missing": [{"what": w, "why": y} for w, y in b.missing]}


def make_folder(parent, now):
    stamp, n = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)), 1
    while True:
        p = parent / ("%s%s-manual" % (stamp, "" if n == 1 else "-%d" % n))
        if not p.exists():
            return p
        n += 1


def write_trace(b, events):
    """The slice, oldest first, the newest TRACE_BYTES of it."""
    keep, size = collections.deque(), 0
    for at, e in events:
        line = json.dumps(b.red.value({"at": round(at, 3), **e}), ensure_ascii=False)
        keep.append(line)
        size += len(line.encode("utf-8")) + 1
        while size > TRACE_BYTES:
            size -= len(keep.popleft().encode("utf-8")) + 1
    if keep:
        b.write("trace.jsonl", "\n".join(keep))
    if len(keep) < len(events):
        b.lacks("trace.jsonl", T("cli.diag.trace_cut", n=len(keep), total=len(events)))
    elif not events:
        b.lacks("trace.jsonl", T("cli.diag.no_trace"))


# ---------------------------------------------------------------- CLI

def add_arguments(q):
    import argparse
    q.add_argument("node", metavar="device", help=T("cli.device.h26"))
    q.add_argument("--since", default=SINCE, metavar=T("cli.timeline.h01"), help=T("cli.timeline.h02"))
    q.add_argument("--out", default=None, metavar=T("cli.meta.dir"), help=T("cli.diag.h_out"))
    q.add_argument("--state-dir", default=None, help=T("cli.timeline.h07"))
    q.add_argument("--hub-file", default=argparse.SUPPRESS, help=T("cli.device.h12"))


def run(a, state_dir):
    from cli.device import hub_file_of
    from cli.report import die
    as_json = getattr(a, "json", False)
    now = time.time()
    try:
        r = collect(state_dir, hub_file_of(a), a.node, timeline.parse_time(a.since, now), a.out, now)
    except (DiagnoseError, timeline.TimelineError) as e:
        return die(str(e), as_json, 2)
    except OSError as e:
        return die("%s: %s" % (type(e).__name__, e), as_json, 1)
    if as_json:
        print(json.dumps({"ok": True, **r}, ensure_ascii=False, indent=2))
        return 0
    print(r["conclusion"])
    print(T("cli.diag.saved", dir=r["dir"], n=len(r["files"])))
    for m in r["missing"]:
        print("  " + T("cli.diag.lacks", what=m["what"], why=m["why"]))
    return 0
