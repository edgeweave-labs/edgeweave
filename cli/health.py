"""weave device health <節點>：一眼看出這台節點穩不穩——這段時間重開機幾次、為什麼、最近一次異常前的 log、已連續開機多久。

資料只有兩個來源，沒有第二套：
  1. Hub 的 trace 檔裡節點發布的 woke（reset＝開機原因、boot＝第幾次開機）：讀檔用 cli/timeline.py 的函式（import，不複製）。
  2. Hub 的 nodehealth（hub/nodehealth.py）在「異常原因的開機」那一刻從 Molt 遠端 log 讀走、存在狀態目錄的 resets.jsonl（log 尾巴、韌體版本、槽）。
只讀檔，不連 Hub、不碰節點。

重開機次數用 boot 序號算，不用連線次數：light sleep 醒來、Hub 重連都不會讓序號變。
兩次 check-in 之間序號 +1＝重開機 1 次（原因是後一次 check-in 帶的 reset）；跳號＝中間還有沒看到的重開機（原因不明）；
序號變小＝斷電過（保存序號的記憶體被清掉），算 1 次。視窗之前的最後一次 check-in 當比較的基準；完全沒有更早的紀錄時，
第一次看到的那次開機不算（不知道它在視窗之前多久就開了）。
"""
import json
import sys
import time

from cli import timeline
from hub import nodehealth

LOOKBACK_S = 30 * 86400          # 往視窗之前找基準 check-in 與「這次開機從什麼時候開始」最多看多久
LOG_SHOWN = 10                   # 最近一次異常顯示幾行 log

REASON_ZH = {
    "power_on": "斷電後重新上電", "external": "外部重置", "software": "軟體要求重開機", "panic": "程式當機",
    "int_wdt": "中斷看門狗逾時", "task_wdt": "工作看門狗逾時", "other_wdt": "看門狗逾時", "deep_sleep": "從深睡醒來",
    "brownout": "電壓掉太低", "sdio": "SDIO 重置", "usb": "USB 重置", "jtag": "除錯器重置", "efuse": "efuse 錯誤",
    "pwr_glitch": "電源突波", "cpu_lockup": "CPU 鎖死", "unknown": "原因不明",
}


class HealthError(Exception):
    pass


def reason_text(reset):
    z = REASON_ZH.get(reset, str(reset))
    return "%s（%s）" % (z, reset) if reset in nodehealth.ABNORMAL else z


def _hub_stopped(path):
    """這個 trace 檔是不是以 hub_stop 結尾（Hub 正常停了）。"""
    import os
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - 4096))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return True
    for line in reversed(tail):
        try:
            return json.loads(line).get("ev") == "hub_stop"
        except ValueError:
            continue
    return False


def _hub_running(state_dir, trace_path):
    """Hub 現在還在跑嗎：trace 不是以 hub_stop 結尾，而且（有 hub.json 的話）裡面記的 pid 還活著。
    Hub 被直接殺掉時不會寫 hub_stop，所以光看 trace 會誤以為節點還連著。"""
    import os
    if _hub_stopped(trace_path):
        return False
    try:
        pid = json.loads((state_dir / "hub.json").read_text()).get("pid")
    except (OSError, ValueError, AttributeError):
        return True
    if not isinstance(pid, int):
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _abnormal_detail(state_dir, node, at, reset, boot):
    """最近一次異常的細節：版本、槽、重開機前的 log（從 resets.jsonl 找同一次開機）。"""
    out = {"at": at, "reset": reset, "boot": boot, "version": None, "slot": None, "log_before_reboot": [], "log_note": None}
    entry = None
    for r in nodehealth.read_resets(state_dir, node):
        if r.get("boot") == boot:
            entry = r
    if entry is None:
        out["log_note"] = "沒有留下重開機前的 log（那時 Hub 還沒開始記錄，或當時讀不到）"
        return out
    out["version"], out["slot"] = entry.get("version"), entry.get("slot")
    lines = entry.get("log") or []
    if entry.get("log_error"):
        out["log_note"] = "沒有留下重開機前的 log：%s" % entry["log_error"]
    elif not lines:
        out["log_note"] = "沒有留下重開機前的 log（節點回的是空的）"
    elif entry.get("boot_line_found", True):
        marker = nodehealth.BOOT_LINE % boot
        idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith(marker)), len(lines))
        out["log_before_reboot"] = lines[:idx][-LOG_SHOWN:]
        if not out["log_before_reboot"]:
            out["log_note"] = "重開機前沒有留下 log（斷電後緩衝是空的）"
    else:
        out["log_before_reboot"] = lines[-LOG_SHOWN:]
        out["log_note"] = "沒有讀到重開機前的 log（開機後寫得太多，舊的已被擠出）；下面是讀到的最後幾行"
    return out


def build(state_dir, node, since, now=None):
    """state_dir：Hub 的狀態目錄（trace 在底下的 logs/）；since：視窗開始的 epoch。"""
    from pathlib import Path
    state_dir = Path(state_dir)
    now = time.time() if now is None else now
    files = timeline.trace_files(state_dir / "logs")
    if not files:
        raise HealthError("%s 裡沒有 trace 檔（trace-*.jsonl）：Hub 在別的狀態目錄嗎？用 --state-dir 指定" % (state_dir / "logs"))
    cover = timeline.coverage(files)
    rows = timeline.checkins(timeline.node_events(files, node, since - LOOKBACK_S, now))
    if not rows:
        known = timeline.names_seen(files)
        raise HealthError("trace 裡沒有節點 %s 的紀錄%s" % (node, ("（最近出現過的節點：%s）" % "、".join(known)) if known else ""))
    inwin = [r for r in rows if r["at"] >= since]
    boot_reported = any(r["boot"] is not None for r in inwin)
    res = {"node": node, "since": since, "until": now, "checkins": len(inwin), "boot_reported": boot_reported, "reboots": None,
           "abnormal": 0, "last_abnormal": None, "uptime_s": None, "uptime_online": False, "uptime_since": None,
           "last_seen": rows[-1]["at"]}
    if boot_reported:
        reboots = {"total": 0, "seen": 0, "missed": 0, "by_reason": {}}
        last_ab = None
        for prev, cur in zip(rows, rows[1:]):
            if cur["at"] < since or prev["boot"] is None or cur["boot"] is None or cur["boot"] == prev["boot"]:
                continue
            gap = cur["boot"] - prev["boot"]
            reboots["seen"] += 1
            reboots["total"] += max(1, gap)               # 序號變小＝斷電過，算 1 次
            reboots["missed"] += max(0, gap - 1)
            why = cur["reset"] or "unknown"
            reboots["by_reason"][why] = reboots["by_reason"].get(why, 0) + 1
            if why in nodehealth.ABNORMAL:
                res["abnormal"] += 1
                last_ab = cur
        res["reboots"] = reboots
        if last_ab is not None:
            res["last_abnormal"] = _abnormal_detail(state_dir, node, last_ab["at"], last_ab["reset"], last_ab["boot"])
        last = rows[-1]
        if last["boot"] is not None:
            j = len(rows) - 1
            while j > 0 and rows[j - 1]["boot"] == last["boot"]:
                j -= 1
            res["uptime_since"] = rows[j]["at"]
            res["uptime_online"] = last["online_s"] is None and _hub_running(state_dir, files[-1][1])
            end = now if res["uptime_online"] else (last["at"] + last["online_s"] if last["online_s"] is not None else cover[-1][1])
            res["uptime_s"] = max(0.0, end - rows[j]["at"])
    return res


def render(r):
    out = []
    head = "%s：%s 到 %s" % (r["node"], timeline.fmt_time(r["since"]), timeline.fmt_time(r["until"]))
    if r["checkins"] == 0:
        return [head + "，這段時間沒有 check-in（最後一次在 %s）" % timeline.fmt_time(r["last_seen"])]
    out.append(head + "，共 %d 次 check-in" % r["checkins"])
    if not r["boot_reported"]:
        out.append("這台節點的韌體沒有回報開機序號（reset／boot），數不出重開機次數；先更新到有回報的韌體。")
        return out
    rb = r["reboots"]
    if rb["total"] == 0:
        out.append("重開機：0 次（開機序號都沒有增加；睡醒、重連 Hub 都不算）")
    else:
        line = "重開機：%d 次" % rb["total"]
        if rb["missed"]:
            line += "（看到 %d 次，中間漏看 %d 次）" % (rb["seen"], rb["missed"])
        out.append(line)
        parts = ["%s %d 次" % (reason_text(k), v) for k, v in sorted(rb["by_reason"].items(), key=lambda kv: -kv[1])]
        if rb["missed"]:
            parts.append("沒看到原因 %d 次" % rb["missed"])
        out.append("  " + "、".join(parts))
    if r["uptime_s"] is not None:
        since = timeline.fmt_time(r["uptime_since"])
        if r["uptime_online"]:
            out.append("目前已連續開機至少 %s（第一次看到是 %s）" % (timeline.fmt_span(r["uptime_s"]), since))
        else:
            out.append("最後一次看到它時，已連續開機至少 %s（這次開機第一次看到是 %s；它現在不在線）" % (timeline.fmt_span(r["uptime_s"]), since))
    la = r["last_abnormal"]
    if la is None:
        out.append("異常重開機：沒有（沒有當機、看門狗或電壓不足）")
        return out
    out.append("異常重開機：%d 次；最近一次 %s，%s" % (r["abnormal"], timeline.fmt_time(la["at"]), reason_text(la["reset"])))
    ver = []
    if la["version"]:
        ver.append("韌體 %s" % la["version"])
    if la["slot"]:
        ver.append("槽 %s" % la["slot"])
    if ver:
        out.append("  當時的" + "、".join(ver))
    if la["log_note"]:
        out.append("  " + la["log_note"])
    if la["log_before_reboot"]:
        out.append("  重開機前的最後 %d 行 log：" % len(la["log_before_reboot"]))
        out += ["    " + t for t in la["log_before_reboot"]]
    return out


def as_json(r):
    iso = lambda t: None if t is None else time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))
    la = r["last_abnormal"]
    return {"node": r["node"], "since": iso(r["since"]), "until": iso(r["until"]), "boot_reported": r["boot_reported"],
            "checkins": r["checkins"], "reboots": r["reboots"], "abnormal": r["abnormal"],
            "last_abnormal": dict(la, at=iso(la["at"])) if la else None,
            "uptime_s": None if r["uptime_s"] is None else round(r["uptime_s"], 1), "uptime_online": r["uptime_online"],
            "uptime_since": iso(r["uptime_since"])}


def add_arguments(q):
    q.add_argument("node", help="節點名稱（Hub trace 裡的名字，例如 metalio-1）")
    q.add_argument("--since", default="24h", metavar="時間", help="從哪裡開始（本地時間：2026-11-20 01:50、01:50，或 3h／90m／2d 以前；預設 24h）")
    q.add_argument("--state-dir", default=None, help="正式場狀態目錄（預設 ~/.local/state/edgeweave；trace 在 logs/，異常記錄在 nodes/）")


def run(a, state_dir):
    """印穩定度，回結束碼。state_dir 是已經解析好的狀態目錄。"""
    try:
        now = time.time()
        r = build(state_dir, a.node, timeline.parse_time(a.since, now), now)
    except (HealthError, timeline.TimelineError) as e:
        print("weave device health：%s" % e, file=sys.stderr)
        return 1
    if getattr(a, "json", False):
        print(json.dumps(as_json(r), ensure_ascii=False, indent=2))
    else:
        print("\n".join(render(r)))
    return 0
