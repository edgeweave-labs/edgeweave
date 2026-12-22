"""weave device timeline <device>: line up the comings and goings of one device from the Hub's trace files.

Why it exists: when a device has been silent for a whole day the questions are "when did it last appear, what was the boot reason before, how many mV
was the battery, how long was the gap, was the Hub running during the gap". All of it is in the Hub's trace (~/.local/state/edgeweave/logs/trace-*.jsonl),
but every Hub restart starts a new file, the `t` of an event is "seconds since the start of this file" and only the file name has the start time
(local time, written by new_trace_path of hub/deploystate.py with time.strftime).
So all files are joined: wall-clock time of an event = time in the file name + t (checked on a real file: the last event's time is about the file's modification time).

One check-in = one manifest of the device (it connected and declared itself) up to its node_down. For each one it prints: local time, wake reason (woke.reason),
boot reason (woke.reset / boot, only when the firmware reports them), battery in millivolts (voltage of sense.battery), how long it was online.
An interval over twice the expected one is marked as a gap, and the part of the gap in which the Hub itself was not recording is worked out (restart or stop; judged by what the files cover).
The expected interval is "the median of the intervals of the check-ins before and after that gap" (a device may change mode during a day: wired standby 5 minutes, deep sleep 15 minutes,
a few seconds while debugging; one number for the whole span would report false gaps); --interval pins it.
Only the trace files are read: no Hub connection, nothing is touched on the device.
"""
import json
import os
import re
import time
from pathlib import Path

from cli.lang import T

GAP_FACTOR = 2.0                 # how many times the expected interval an interval must exceed to be a gap
DEFAULT_INTERVAL_S = 300.0       # the expected interval when there are no neighbours to compare: the timed check-in of wired standby, 300 seconds
MIN_EXPECTED_S = 60.0            # lower bound of the expected interval: check-ins every few seconds while debugging must not make "half a minute without one" a gap
NEIGHBORS = 5                    # how many intervals before and after a gap are looked at
TRACE_NAME = re.compile(r"^trace-(\d{8}-\d{6})\.jsonl$")
SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class TimelineError(Exception):
    pass


# ---------------------------------------------------------------- 時間

def parse_time(text, now=None):
    """Local time: `2026-11-20 01:50` (seconds optional; T also works), `2026-11-20`, `01:50` (today), `3h` / `90m` / `2d` (that long ago, a leading - is allowed)."""
    now = time.time() if now is None else now
    s = str(text).strip()
    m = re.fullmatch(r"-?(\d+(?:\.\d+)?)([smhd])", s)
    if m:
        return now - float(m.group(1)) * SECONDS[m.group(2)]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(s, fmt))
        except ValueError:
            pass
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            t = time.strptime(s, fmt)
        except ValueError:
            continue
        d = time.localtime(now)
        return time.mktime((d.tm_year, d.tm_mon, d.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, 0, 0, -1))
    raise TimelineError(T("cli.timeline.err.time", text=repr(text)))


def fmt_time(t):
    return time.strftime("%m-%d %H:%M:%S", time.localtime(t))


def fmt_span(seconds):
    s = int(round(seconds))
    if s < 120:
        return T("cli.timeline.span.s", n=s)
    m = s // 60
    if m < 120:
        return T("cli.timeline.span.m", n=m)
    h, m = divmod(m, 60)
    if h < 48:
        return T("cli.timeline.span.h", h=h, m=m)
    return T("cli.timeline.span.d", d=h // 24, h=h % 24)


# ---------------------------------------------------------------- 讀 trace 檔

def trace_files(logs_dir):
    """[(開始的牆上時間, 路徑)]，由舊到新。檔名不合規格的略過。"""
    out = []
    for p in Path(logs_dir).glob("trace-*.jsonl"):
        m = TRACE_NAME.match(p.name)
        if m:
            out.append((time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S")), p))
    return sorted(out)


def last_t(path, chunk=65536):
    """檔案最後一筆完整事件的 t（Hub 被殺掉時最後一行可能寫一半，往前找）。沒有就回 0。"""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        f.seek(max(0, size - chunk))
        tail = f.read().decode("utf-8", "replace").splitlines()
    for line in reversed(tail):
        try:
            return float(json.loads(line)["t"])
        except (ValueError, KeyError, TypeError):
            continue
    return 0.0


def coverage(files):
    """[(開始, 結束)]：每個檔涵蓋的牆上時間（Hub 在記錄的時段）。"""
    return [(start, start + last_t(p)) for start, p in files]


def node_events(files, node, lo, hi):
    """依時間順序產生 (牆上時間, 事件)：只含這個節點（事件的 name 是它，或沒有 name 但 node_id 是它）、時間在 [lo, hi]。
    先用子字串擋掉不相關的行，不整檔 json 解析（一個檔可以到十幾 MB）。"""
    from hub import ids
    nid = "0x%016x" % ids.node_id_for(node)
    return _scan(files, lo, hi, ('"name": %s' % json.dumps(node), nid), lambda e: e.get("name") == node or (e.get("name") is None and e.get("node_id") == nid))


def device_events(files, node, lo, hi, apps=()):
    """Everything the trace has to say about a device in [lo, hi]: what node_events gives, the calls to it, the decisions about the apps that run on it, and the events of `apps` (the Hub's apps that use it)."""
    from hub import ids
    nid = "0x%016x" % ids.node_id_for(node)
    apps = set(apps)

    def about(e):
        return (node in (e.get("name"), e.get("target"), e.get("node"), e.get("source")) or e.get("node_id") == nid or str(e.get("subject", "")).endswith("@" + node)
                or (str(e.get("ev")).startswith("app_") and e.get("app") in apps) or e.get("ev") in ("hub_listen", "hub_stop"))
    return _scan(files, lo, hi, [json.dumps(node), nid, "@%s\"" % node, '"ev": "hub_'] + ['"app": %s' % json.dumps(a) for a in apps], about)


def _scan(files, lo, hi, needles, about):
    """(wall time, event) of the lines that contain one of `needles` and are `about` the device, in [lo, hi]."""
    for (start, p), (c0, c1) in zip(files, coverage(files)):
        if c1 < lo or c0 > hi:
            continue
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                if not any(n in line for n in needles):
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not about(e):
                    continue
                at = start + float(e.get("t", 0))
                if lo <= at <= hi:
                    yield at, e


def names_seen(files, limit=2):
    """trace 裡出現過的節點名（給「找不到節點」的錯誤訊息）：只看最新的幾個檔的 manifest。"""
    seen = []
    for _, p in files[-limit:]:
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"ev": "manifest"' in line:
                    try:
                        n = json.loads(line).get("name")
                    except ValueError:
                        continue
                    if n and n not in seen:
                        seen.append(n)
    return seen


# ---------------------------------------------------------------- 一次一次的 check-in

def checkins(events):
    """把 (at, event) 串成 check-in：manifest 開始，node_down 結束（Hub 先停了就沒有結束，在線時間未知）。"""
    out, cur = [], None
    for at, e in events:
        ev = e.get("ev")
        if ev == "manifest":
            cur = {"at": at, "boot_id": e.get("boot_id"), "reason": None, "reset": None, "boot": None, "mv": None,
                   "failures": 0, "missed": 0, "offline": False, "online_s": None, "power": None, "fail_log": None}
            out.append(cur)
        elif cur is None:
            continue
        elif ev == "publish" and e.get("status") == "ACCEPTED":
            v = e.get("value")
            if e.get("data") == "woke" and isinstance(v, dict) and cur["reason"] is None:
                cur.update(reason=v.get("reason"), reset=v.get("reset"), boot=v.get("boot"), failures=v.get("failures", 0),
                           missed=v.get("missed", 0), offline=bool(v.get("offline")), power=v.get("power"), fail_log=v.get("fail_log"))
            elif e.get("data") == "voltage" and cur["mv"] is None and isinstance(v, (int, float)):
                cur["mv"] = v
        elif ev == "node_down" and cur["online_s"] is None:
            cur["online_s"] = round(at - cur["at"], 1)
    return out


def median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else None


def expected_for(deltas, i, override=None):
    """第 i 個間隔（deltas[i]）的預期間隔：--interval 優先；否則前後各 NEIGHBORS 個間隔（不含自己）的中位數，至少 MIN_EXPECTED_S。
    i 超出範圍（最後一次之後還沒來的那一段）就看最後 NEIGHBORS 個。"""
    if override:
        return float(override)
    near = deltas[max(0, i - NEIGHBORS):i] + deltas[i + 1:i + 1 + NEIGHBORS]
    m = median(near)
    return max(MIN_EXPECTED_S, m) if m is not None else DEFAULT_INTERVAL_S


def hub_down_between(cover, a, b):
    """[a, b] 裡沒有任何 trace 檔涵蓋的秒數＝Hub 沒在記錄（重啟、停機，或那段的檔案已被輪替掉）。"""
    covered = 0.0
    for c0, c1 in cover:
        covered += max(0.0, min(b, c1) - max(a, c0))
    return max(0.0, (b - a) - covered)


def find_gaps(rows, interval, cover, end_ref=None):
    """間隔超過 GAP_FACTOR×預期的地方；end_ref 給了就也看「最後一次之後到 end_ref」。每個空窗帶自己的 expected_s。"""
    deltas = [b["at"] - a["at"] for a, b in zip(rows, rows[1:])]
    gaps = []
    for i, d in enumerate(deltas):
        exp = expected_for(deltas, i, interval)
        if d > exp * GAP_FACTOR:
            gaps.append({"from": rows[i]["at"], "to": rows[i + 1]["at"], "seconds": d, "ended": True, "expected_s": exp,
                         "hub_down_s": hub_down_between(cover, rows[i]["at"], rows[i + 1]["at"])})
    if rows and end_ref is not None:
        d = end_ref - rows[-1]["at"]
        exp = expected_for(deltas, len(deltas), interval)
        if d > exp * GAP_FACTOR:
            gaps.append({"from": rows[-1]["at"], "to": end_ref, "seconds": d, "ended": False, "expected_s": exp,
                         "hub_down_s": hub_down_between(cover, rows[-1]["at"], end_ref)})
    return gaps


# ---------------------------------------------------------------- 組起來

def build(logs_dir, node, since=None, until=None, interval=None, now=None):
    now = time.time() if now is None else now
    files = trace_files(logs_dir)
    if not files:
        raise TimelineError(T("cli.timeline.err.no_trace", dir=logs_dir))
    cover = coverage(files)
    lo = since if since is not None else 0.0
    hi = until if until is not None else now
    rows = checkins(node_events(files, node, lo, hi))
    if not rows:
        known = names_seen(files)
        raise TimelineError(T("cli.timeline.err.no_checkins", node=node, known=T("cli.timeline.err.known", list=T("cli.list_sep").join(known)) if known else ""))
    # 「最後一次之後」只算到 trace 還有記錄的最晚時間：Hub 自己停了就不能說節點沒來
    end_ref = min(hi, cover[-1][1])
    gaps = find_gaps(rows, interval, cover, end_ref)
    return {"node": node, "interval_s": interval, "checkins": rows, "gaps": gaps,
            "trace_from": cover[0][0], "trace_to": cover[-1][1], "window_from": since, "window_to": hi}


def render(tl):
    rows, gaps = tl["checkins"], tl["gaps"]
    how = T("cli.timeline.how.fixed", span=fmt_span(tl["interval_s"])) if tl["interval_s"] else T("cli.timeline.how.median", n=NEIGHBORS, span=fmt_span(MIN_EXPECTED_S))
    out = [T("cli.timeline.head", node=tl["node"], first=fmt_time(rows[0]["at"]), last=fmt_time(rows[-1]["at"]), n=len(rows), factor=GAP_FACTOR, how=how)]
    if tl["window_from"] is not None and tl["window_from"] < tl["trace_from"]:
        out.append(T("cli.timeline.rotated", when=fmt_time(tl["trace_from"])))
    out.append("%-14s  %-10s  %-18s  %-8s  %s" % (T("cli.timeline.col.time"), T("cli.timeline.col.reason"), T("cli.timeline.col.boot"),
                                                  T("cli.timeline.col.battery"), T("cli.timeline.col.notes")))
    gap_after = {g["from"]: g for g in gaps if g["ended"]}
    prev = None
    for r in rows:
        if r["boot"] is not None or r["reset"] is not None:
            changed = prev is None or (r["boot"], r["reset"]) != (prev["boot"], prev["reset"])
        else:
            changed = False
        boot = ""
        if changed:
            boot = (r["reset"] or "?") + (T("cli.timeline.boot_n", n=r["boot"]) if r["boot"] is not None else "")
            if prev is not None and prev["boot"] is not None and r["boot"] is not None and r["boot"] - prev["boot"] > 1:
                boot += T("cli.timeline.boot_skip")
        notes = [fmt_span(r["online_s"]) if r["online_s"] is not None else T("cli.timeline.online_unknown")]
        if r["failures"]:
            notes.append(T("cli.timeline.note.failures", n=r["failures"]))
        if r["missed"]:
            notes.append(T("cli.timeline.note.missed", n=r["missed"]))
        if r["offline"]:
            notes.append(T("cli.timeline.note.offline"))
        out.append("%-14s  %-10s  %-18s  %-8s  %s" % (fmt_time(r["at"]), r["reason"] or "-", boot or ("" if prev else "-"),
                                                       ("%d mV" % r["mv"]) if r["mv"] is not None else "-", T("cli.timeline.sep").join(notes)))
        g = gap_after.get(r["at"])
        if g:
            out.append(gap_line(g))
        prev = r
    tail = [g for g in gaps if not g["ended"]]
    if tail:
        out.append(gap_line(tail[0]))
    if not gaps:
        out.append(T("cli.timeline.no_gaps", factor=GAP_FACTOR))
    return out


def gap_line(g):
    to = fmt_time(g["to"]) if g["ended"] else fmt_time(g["to"]) + T("cli.timeline.gap.open")
    s = T("cli.timeline.gap", span=fmt_span(g["seconds"]), from_=fmt_time(g["from"]), to=to, expected=fmt_span(g["expected_s"]),
          times=g["seconds"] / g["expected_s"])
    if g["hub_down_s"] >= 1:
        s += T("cli.timeline.gap.hub_down", span=fmt_span(g["hub_down_s"]))
    return s


def as_json(tl):
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))
    return {"node": tl["node"], "interval_s": tl["interval_s"],
            "trace_from": iso(tl["trace_from"]), "trace_to": iso(tl["trace_to"]),
            "checkins": [dict(r, at=iso(r["at"]), epoch=r["at"]) for r in tl["checkins"]],
            "gaps": [dict(g, **{"from": iso(g["from"]), "to": iso(g["to"])}) for g in tl["gaps"]]}


# ---------------------------------------------------------------- CLI

def add_arguments(q):
    q.add_argument("node", help=T("cli.timeline.h00"))
    q.add_argument("--since", default="24h", metavar=T("cli.timeline.h01"), help=T("cli.timeline.h02"))
    q.add_argument("--until", default=None, metavar=T("cli.timeline.h01"), help=T("cli.timeline.h04"))
    q.add_argument("--interval", type=float, default=None, metavar=T("cli.timeline.h05"), help=T("cli.timeline.h06"))
    q.add_argument("--state-dir", default=None, help=T("cli.timeline.h07"))


def run(a, state_dir):
    """印時間線，回結束碼。state_dir 是已經解析好的狀態目錄（Path）。"""
    import sys
    try:
        now = time.time()
        tl = build(state_dir / "logs", a.node, parse_time(a.since, now), parse_time(a.until, now) if a.until else None,
                   a.interval, now)
    except TimelineError as e:
        print("weave device timeline" + T("cli.device.colon") + str(e), file=sys.stderr)
        return 1
    if getattr(a, "json", False):
        print(json.dumps(as_json(tl), ensure_ascii=False, indent=2))
    else:
        print("\n".join(render(tl)))
    return 0
