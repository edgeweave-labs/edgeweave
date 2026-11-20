"""weave device timeline <節點>：從 Hub 的 trace 檔把一個節點的來去排成時間線。

為什麼有它：節點沉默一整天時，要回答「它什麼時候最後一次出現、之前是什麼開機原因、電池幾 mV、空窗多久、
空窗期間 Hub 有沒有在跑」。這些都在 Hub 的 trace 裡（~/.local/state/edgeweave/logs/trace-*.jsonl），但一個 Hub 重啟就換一個檔，
事件的 t 是「從這個檔開始起算的秒數」，檔名才有開始時間（本地時間，hub/deploystate.py 的 new_trace_path 用 time.strftime 寫的）。
這裡把所有檔接起來：事件的牆上時間 ＝ 檔名時間 ＋ t（對過真檔：最後一筆事件的時間 ≈ 檔案的修改時間）。

一次 check-in ＝ 節點的一次 manifest（連上並宣告）到它的 node_down。每次印：本地時間、醒來原因（woke.reason）、
開機原因（woke.reset／boot，韌體有回報才有）、電池毫伏（sense.battery 的 voltage）、在線多久。
間隔超過預期間隔 2 倍就標「空窗」，並算出空窗裡有多少時間是 Hub 自己沒在記錄（重啟或停機，看檔案的涵蓋範圍）。
預期間隔看「那個空窗前後各幾次 check-in 的間隔中位數」（節點一天裡可能換模式：有線待命 5 分鐘、深睡 15 分鐘、除錯時幾秒一次，
全段取一個數會誤報），--interval 可以釘死。
只讀 trace 檔，不連 Hub、不碰節點。
"""
import json
import os
import re
import time
from pathlib import Path

GAP_FACTOR = 2.0                 # 間隔超過預期間隔的幾倍才算空窗
DEFAULT_INTERVAL_S = 300.0       # 沒有鄰居可比時的預期間隔：有線待命的定時 check-in 預設 300 秒
MIN_EXPECTED_S = 60.0            # 預期間隔的下限：除錯時幾秒一次的連續 check-in 不該讓「半分鐘沒來」被當成空窗
NEIGHBORS = 5                    # 空窗前後各看幾個間隔
TRACE_NAME = re.compile(r"^trace-(\d{8}-\d{6})\.jsonl$")
SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class TimelineError(Exception):
    pass


# ---------------------------------------------------------------- 時間

def parse_time(text, now=None):
    """本地時間：`2026-11-20 01:50`（可省秒；T 也行）、`2026-11-20`、`01:50`（今天）、`3h`／`90m`／`2d`（多久以前，前面可加 -）。"""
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
    raise TimelineError("看不懂的時間：%r（寫 2026-11-20 01:50、01:50、或 3h／90m／2d 這種「多久以前」）" % text)


def fmt_time(t):
    return time.strftime("%m-%d %H:%M:%S", time.localtime(t))


def fmt_span(seconds):
    s = int(round(seconds))
    if s < 120:
        return "%d 秒" % s
    m = s // 60
    if m < 120:
        return "%d 分鐘" % m
    h, m = divmod(m, 60)
    if h < 48:
        return "%d 小時 %d 分" % (h, m)
    return "%d 天 %d 小時" % (h // 24, h % 24)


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
    needles = ('"name": %s' % json.dumps(node), nid)
    for (start, p), (c0, c1) in zip(files, coverage(files)):
        if c1 < lo or c0 > hi:
            continue
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                if needles[0] not in line and needles[1] not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("name") not in (node, None) or (e.get("name") is None and e.get("node_id") != nid):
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
                   "failures": 0, "missed": 0, "offline": False, "online_s": None}
            out.append(cur)
        elif cur is None:
            continue
        elif ev == "publish" and e.get("status") == "ACCEPTED":
            v = e.get("value")
            if e.get("data") == "woke" and isinstance(v, dict) and cur["reason"] is None:
                cur.update(reason=v.get("reason"), reset=v.get("reset"), boot=v.get("boot"), failures=v.get("failures", 0),
                           missed=v.get("missed", 0), offline=bool(v.get("offline")))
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
        raise TimelineError("%s 裡沒有 trace 檔（trace-*.jsonl）：Hub 在別的狀態目錄嗎？用 --state-dir 指定" % logs_dir)
    cover = coverage(files)
    lo = since if since is not None else 0.0
    hi = until if until is not None else now
    rows = checkins(node_events(files, node, lo, hi))
    if not rows:
        known = names_seen(files)
        raise TimelineError("trace 裡這段時間沒有節點 %s 的 check-in%s" % (node, ("（最近出現過的節點：%s）" % "、".join(known)) if known else ""))
    # 「最後一次之後」只算到 trace 還有記錄的最晚時間：Hub 自己停了就不能說節點沒來
    end_ref = min(hi, cover[-1][1])
    gaps = find_gaps(rows, interval, cover, end_ref)
    return {"node": node, "interval_s": interval, "checkins": rows, "gaps": gaps,
            "trace_from": cover[0][0], "trace_to": cover[-1][1], "window_from": since, "window_to": hi}


def render(tl):
    rows, gaps = tl["checkins"], tl["gaps"]
    how = "指定 %s" % fmt_span(tl["interval_s"]) if tl["interval_s"] else "依前後 %d 次 check-in 的間隔中位數，至少 %s" % (NEIGHBORS, fmt_span(MIN_EXPECTED_S))
    out = ["%s：%s → %s，%d 次 check-in；間隔超過預期的 %g 倍標空窗（預期間隔：%s）" % (
        tl["node"], fmt_time(rows[0]["at"]), fmt_time(rows[-1]["at"]), len(rows), GAP_FACTOR, how)]
    if tl["window_from"] is not None and tl["window_from"] < tl["trace_from"]:
        out.append("注意：trace 最舊只到 %s（更早的檔案已被輪替掉），這之前的事這裡看不到" % fmt_time(tl["trace_from"]))
    out.append("%-14s  %-10s  %-18s  %-8s  %s" % ("時間", "醒來原因", "開機原因", "電池", "在線／備註"))
    gap_after = {g["from"]: g for g in gaps if g["ended"]}
    prev = None
    for r in rows:
        if r["boot"] is not None or r["reset"] is not None:
            changed = prev is None or (r["boot"], r["reset"]) != (prev["boot"], prev["reset"])
        else:
            changed = False
        boot = ""
        if changed:
            boot = (r["reset"] or "?") + ("（第 %d 次）" % r["boot"] if r["boot"] is not None else "")
            if prev is not None and prev["boot"] is not None and r["boot"] is not None and r["boot"] - prev["boot"] > 1:
                boot += " 跳號"
        notes = [fmt_span(r["online_s"]) if r["online_s"] is not None else "在線時間不明"]
        if r["failures"]:
            notes.append("之前連不上 %d 次" % r["failures"])
        if r["missed"]:
            notes.append("沒人理 %d 次" % r["missed"])
        if r["offline"]:
            notes.append("畫面有離線標記")
        out.append("%-14s  %-10s  %-18s  %-8s  %s" % (fmt_time(r["at"]), r["reason"] or "-", boot or ("" if prev else "-"),
                                                       ("%d mV" % r["mv"]) if r["mv"] is not None else "-", "，".join(notes)))
        g = gap_after.get(r["at"])
        if g:
            out.append(gap_line(g))
        prev = r
    tail = [g for g in gaps if not g["ended"]]
    if tail:
        out.append(gap_line(tail[0]))
    if not gaps:
        out.append("沒有空窗（所有間隔都在預期間隔的 %g 倍以內）" % GAP_FACTOR)
    return out


def gap_line(g):
    to = fmt_time(g["to"]) if g["ended"] else fmt_time(g["to"]) + "（trace 涵蓋到這裡，節點之後沒有再出現）"
    s = "!! 空窗 %s：%s → %s（預期間隔約 %s，%.0f 倍）" % (fmt_span(g["seconds"]), fmt_time(g["from"]), to, fmt_span(g["expected_s"]),
                                                       g["seconds"] / g["expected_s"])
    if g["hub_down_s"] >= 1:
        s += "；其中 Hub 沒在記錄 %s（重啟、停機，或該段檔案已輪替）" % fmt_span(g["hub_down_s"])
    return s


def as_json(tl):
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))
    return {"node": tl["node"], "interval_s": tl["interval_s"],
            "trace_from": iso(tl["trace_from"]), "trace_to": iso(tl["trace_to"]),
            "checkins": [dict(r, at=iso(r["at"]), epoch=r["at"]) for r in tl["checkins"]],
            "gaps": [dict(g, **{"from": iso(g["from"]), "to": iso(g["to"])}) for g in tl["gaps"]]}


# ---------------------------------------------------------------- CLI

def add_arguments(q):
    q.add_argument("node", help="節點名稱（Hub trace 裡的名字，例如 touchbar-1）")
    q.add_argument("--since", default="24h", metavar="時間", help="從哪裡開始（本地時間：2026-11-20 01:50、01:50，或 3h／90m／2d 以前；預設 24h）")
    q.add_argument("--until", default=None, metavar="時間", help="到哪裡為止（格式同 --since；預設現在）")
    q.add_argument("--interval", type=float, default=None, metavar="秒", help="預期的 check-in 間隔；不給就看每個空窗前後的間隔中位數")
    q.add_argument("--state-dir", default=None, help="正式場狀態目錄（預設 ~/.local/state/edgeweave；trace 在底下的 logs/）")


def run(a, state_dir):
    """印時間線，回結束碼。state_dir 是已經解析好的狀態目錄（Path）。"""
    import sys
    try:
        now = time.time()
        tl = build(state_dir / "logs", a.node, parse_time(a.since, now), parse_time(a.until, now) if a.until else None,
                   a.interval, now)
    except TimelineError as e:
        print("weave device timeline：%s" % e, file=sys.stderr)
        return 1
    if getattr(a, "json", False):
        print(json.dumps(as_json(tl), ensure_ascii=False, indent=2))
    else:
        print("\n".join(render(tl)))
    return 0
