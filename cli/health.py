"""weave device health <節點>：一眼看出這台節點穩不穩——這段時間重開機幾次、為什麼、最近一次異常前的 log、已連續開機多久。

資料只有這幾個來源，沒有第二套：
  1. Hub 的 trace 檔裡節點發布的 woke（reset＝開機原因、boot＝第幾次開機）：讀檔用 cli/timeline.py 的函式（import，不複製）。
  2. 互動延遲：woke 的電源紀錄裡的 lat（自上一次成功回報以來的直方圖），視窗內各筆相加之後算 p50／p90／最長（hub/nodehealth.py 的純函式）。
  3. Hub 的 nodehealth（hub/nodehealth.py）在「異常原因的開機」那一刻從 Molt 遠端 log 讀走、存在狀態目錄的 resets.jsonl（log 尾巴、韌體版本、槽）。
只讀檔，不連 Hub、不碰節點。

重開機次數用 boot 序號算，不用連線次數：light sleep 醒來、Hub 重連都不會讓序號變。
兩次 check-in 之間序號 +1＝重開機 1 次（原因是後一次 check-in 帶的 reset）；跳號＝中間還有沒看到的重開機（原因不明）；
序號變小＝斷電過（保存序號的記憶體被清掉），算 1 次。視窗之前的最後一次 check-in 當比較的基準；完全沒有更早的紀錄時，
第一次看到的那次開機不算（不知道它在視窗之前多久就開了）。
"""
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

from cli import timeline
from cli.lang import T
from cli.mydevices import ble_problem_text
from hub import crashdecode, deployschedule, devices, msg, nodehealth, triallog

LOOKBACK_S = 30 * 86400          # 往視窗之前找基準 check-in 與「這次開機從什麼時候開始」最多看多久
LOG_SHOWN = 10                   # 最近一次異常顯示幾行 log

TIERS = ("clock", "sync", "user", "maintenance")         # what kept the device awake: the order of PowerRecord.awake_ms
PHASES = ("draw", "queue", "epd")
WHYS = ("partial", "debt", "piggyback", "page")
CHAIN = 3                    # 一句話裡最多放幾層「檔:行號」
ABORT_FUNCS = ("panic_abort", "esp_system_abort", "__assert_func", "abort")     # 主動中止的處理流程（Xtensa 的 abort 用一條非法指令停下來）：真正的原因在它們的呼叫者


class HealthError(Exception):
    pass


def word(group, code):
    """The catalog's words for a code of the contract or the Hub (cli.health.<group>.<code>); a code nobody has words for yet is shown as it is."""
    key = "cli.health.%s.%s" % (group, code)
    text = T(key)
    return text if text != key else str(code)


def reason_text(reset):
    z = word("reset", reset)
    return T("cli.health.code", text=z, code=reset) if reset in nodehealth.ABNORMAL else z


def _after(fmt, text):
    """What a stored sentence holds in the places of the format it was written with, or None when it is another sentence."""
    m = re.fullmatch("(.*)".join(re.escape(x) for x in re.split(r"%(?:\.\d)?[sdf]", fmt)), str(text), re.S)
    return m.groups() if m else None


def read_error(text):
    """Why the log could not be read, as the Hub stored it (entry["log_error"]), in the reader's language; an error nobody has words for is shown as it is."""
    got = _after(nodehealth.NO_CAP, text)
    if got:
        return T("cli.health.read.no_cap", kind=got[0])
    if text in (msg.NOT_CONNECTED, msg.WENT_AWAY):
        return T("cli.health.read.offline")
    got = _after(msg.NO_ANSWER, text)
    return T("cli.health.read.timeout", s=got[0]) if got else str(text)


def not_decoded(dec, app=None):
    """Why a crash was not decoded (`app`: what its summary says about the image): from the state of the record; its stored `reason` is only for a person who reads the file."""
    if not isinstance(dec, dict):
        return T("cli.health.decode.not_yet")
    state, stored = dec.get("state"), str(dec.get("reason") or "")
    if state != crashdecode.FAILED:
        key = "cli.health.decode.%s" % state
        text = T(key, app=dec.get("app") or app or "?", tool=crashdecode.TOOL)
        return text if text != key else stored or T("cli.health.decode.unknown")
    if stored == crashdecode.NO_FRAMES:
        return T("cli.health.decode.no_frames")
    got = _after(crashdecode.FAILED_WHY, stored)
    why = got[0] if got else stored
    ended = _after(crashdecode.TOOL_EXIT, why)
    if ended:
        why = T("cli.health.decode.exit", code=ended[0], text=ended[1])
    return T("cli.health.decode.failed", why=why) if why else T("cli.health.decode.unknown")


def short_frame(f):
    """解碼出的一層 → `檔名:行號`（只留檔名；完整路徑在 --json）。"""
    name = str(f.get("file") or "?").rsplit("/", 1)[-1]
    return "%s:%s" % (name, f["line"]) if f.get("line") is not None else name


def aborted(decoded):
    """解碼結果最前面是 abort／assert 的處理流程：不是程式踩到壞指令，是程式自己叫停（assert 失敗、配置記憶體失敗…）。"""
    frames = (decoded or {}).get("frames") or []
    return bool(frames) and frames[0].get("func") in ABORT_FUNCS


def frame_chain(decoded, n=CHAIN):
    """解碼結果最前面幾層（pc 先、再往呼叫者），相鄰重複的合併；開頭那幾層 abort 的處理流程跳過（它們不說明為什麼停）。"""
    out, lead = [], True
    for f in (decoded or {}).get("frames") or []:
        if lead and f.get("func") in ABORT_FUNCS:
            continue
        lead = False
        t = short_frame(f)
        if not out or out[-1] != t:
            out.append(t)
    return out[:n]


def what_crashed(entry):
    """一筆 resets.jsonl 紀錄 → 一句話說誰當機、在哪裡：「nimble_host 當機（執行了不合法的指令），ble_gatts.c:1723 ← ew_ble_gatt.cpp:331」。
    解不出來就留原始位址並說為什麼；紀錄沒有當機摘要（看門狗、電壓不足、舊韌體）就說原因。"""
    p = crashdecode.parse_panic(entry.get("panic"))
    if not p["task"]:
        return T("cli.health.crash.no_summary", reset=reason_text(entry.get("reset")))
    cause = p["cause_name"] if p["cause_name"] and p["cause_name"] != "cause" else "cause=%s" % p["cause"]
    dec = entry.get("decoded")
    name = word("cause", p["cause_name"])
    what = T("cli.health.cause_abort") if aborted(dec) else name if name != str(p["cause_name"]) else None
    text = T("cli.health.crash.task", task=p["task"], cause=T("cli.health.crash.cause", text=what, cause=cause) if what else cause)
    chain = frame_chain(dec) if isinstance(dec, dict) and dec.get("state") == crashdecode.OK else []
    if chain:
        return T("cli.health.crash.at", crash=text, chain=" ← ".join(chain))
    return T("cli.health.crash.raw", crash=text, pc=p["pc"] or "?", why=not_decoded(dec, p["app"]))


TRIAL_TAIL = 2               # 一句話裡放試開機 log 的最後幾行
CLIP = 100                   # 一行 log 在一句話裡最多留幾個字


def clip(text, n=CLIP):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def trial_cause(row):
    """一次試開機的 log（hub/triallog.py 存的索引那一筆）→ 一句話：log 最後幾行說了什麼、之後是怎麼結束的（接下來那次開機的重置原因）。沒有當機紀錄時，原因只能從這裡看。"""
    ended = row.get("reset")
    how = T("cli.health.trial.ended", reset=reason_text(ended)) if ended else T("cli.health.trial.ended_unknown")
    tail = [clip(t) for t in row.get("tail") or [] if str(t).strip()][-TRIAL_TAIL:]
    if not tail:
        return T("cli.health.trial.no_lines", how=how)
    return T("cli.health.trial.tail", n=row.get("lines") or len(tail), tail=T("cli.health.trial.quotes").join(tail), how=how)


def failure_sentence(version, entry, trial=None):
    """韌體更新失敗的一句話。entry 是連上的當機紀錄（沒有就是 None）；trial 是連上的試開機 log（沒有就是 None）。
    有當機摘要就說當機；沒有當機摘要但有試開機 log，就根據 log 說（最後幾行、怎麼結束的），不再只說「沒有當機紀錄」。"""
    if entry and entry.get("panic"):
        why = what_crashed(entry)
    elif trial:
        why = T("cli.health.ota.trial", why=trial_cause(trial))
    else:
        why = what_crashed(entry) if entry else T("cli.health.no_crash_record")
    return _failed(version, why)


def _failed(version, why):
    return T("cli.health.ota.failed", version=version or T("cli.health.ota.new"), why=why)


def ota_failure(state_dir, status):
    """被退回（rejected）的進度檔 → {"version", "keys", "crashes", "sentence"}：crash_keys 是引用，內容讀 resets.jsonl（只有一份）。"""
    keys = list(status.get("crash_keys") or [])
    rows = {r.get("key"): r for r in nodehealth.read_resets(state_dir, status.get("node"))}
    crashes = [rows[k] for k in keys if k in rows]
    pick = next((c for c in crashes if c.get("panic")), crashes[0] if crashes else None)
    tkeys = list(status.get("trial_keys") or [])
    trows = {r.get("key"): r for r in triallog.read_trials(state_dir, status.get("node"))}
    trials = [trows[k] for k in tkeys if k in trows]
    tpick = trials[-1] if trials else None                       # 最近一次試開機（同一個版本被退回兩次時，最新的那一次說明現在的狀況）
    if keys and pick is None and tpick is None:
        sentence = _failed(status.get("to"), T("cli.health.ota.crash_gone", n=nodehealth.MAX_ENTRIES))
    elif tkeys and tpick is None and not (pick and pick.get("panic")):
        sentence = _failed(status.get("to"), T("cli.health.ota.trial_gone", n=triallog.MAX_ENTRIES))
    else:
        sentence = failure_sentence(status.get("to"), pick, tpick)
    return {"version": status.get("to"), "keys": keys, "crashes": crashes, "trial_keys": tkeys, "trials": trials, "sentence": sentence}


def ota_status(state_dir, node):
    try:
        with open(Path(state_dir) / "firmware" / ("ota-status-%s.json" % node), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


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
    out = {"at": at, "reset": reset, "boot": boot, "version": None, "slot": None, "log_before_reboot": [], "log_note": None, "panic_record": [], "panic_same_image": None,
           "key": None, "decoded": None, "conclusion": None, "trial": None}
    entry = None
    for r in nodehealth.read_resets(state_dir, node):
        if r.get("boot") == boot:
            entry = r
    if entry is None:
        out["log_note"] = T("cli.health.log.none_then")
        return out
    out["version"], out["slot"] = entry.get("version"), entry.get("slot")
    out["key"], out["decoded"] = entry.get("key"), entry.get("decoded")
    trial = next((r for r in triallog.read_trials(state_dir, node) if r.get("key") == entry.get("trial_key")), None) if entry.get("trial_key") else None
    out["trial"] = trial
    st = ota_status(state_dir, node)
    if st.get("state") == "rejected" and entry.get("key") in (st.get("crash_keys") or ()):
        out["conclusion"] = failure_sentence(st.get("to"), entry, trial)      # 這一筆就是韌體更新被退回的證據
    elif entry.get("panic"):
        out["conclusion"] = T("cli.health.concl.crash", why=what_crashed(entry))
    elif trial:
        out["conclusion"] = T("cli.health.concl.trial", why=trial_cause(trial))
    out["panic_record"] = [_panic_text(t) for t in entry.get("panic") or []]
    out["panic_same_image"] = entry.get("crash_same_image")         # False：當機的是退回前的那一版（節點讀自己的 core dump 回報的）；None：不知道
    lines = entry.get("log") or []
    if entry.get("log_error"):
        out["log_note"] = T("cli.health.log.none_why", why=read_error(entry["log_error"]))
    elif not lines:
        out["log_note"] = T("cli.health.log.none_empty")
    elif entry.get("boot_line_found", True):
        marker = nodehealth.BOOT_LINE % boot
        idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith(marker)), len(lines))
        out["log_before_reboot"] = lines[:idx][-LOG_SHOWN:]
        if not out["log_before_reboot"]:
            out["log_note"] = T("cli.health.log.none_lost")
    else:
        out["log_before_reboot"] = lines[-LOG_SHOWN:]
        out["log_note"] = T("cli.health.log.pushed_out")
    return out


def _panic_text(line):
    """遠端 log 的一行 `W (812) lastpanic: task=ui …` 去掉時間與 tag，只留內容。"""
    return line.split(nodehealth.PANIC_TAG, 1)[-1].strip()


def power_summary(rows, since):
    """從 check-in 的電源紀錄（woke.power，自開機起累計）算：電池上每小時掉幾 %、各層醒著的時間佔比。
    只用視窗內、同一次開機、相鄰兩筆都有紀錄的組；掉電百分比只算兩筆都「沒有外部供電」的組（充電中的電量上升不能當用量）。
    沒有任何一組可用就回 None（韌體沒回報、或視窗內只有一筆）。"""
    pairs = awake = asleep = 0
    tier = [0, 0, 0, 0]
    drain_pct = drain_s = 0.0
    last = None
    for prev, cur in zip(rows, rows[1:]):
        a, b = prev.get("power"), cur.get("power")
        if cur["at"] < since or not isinstance(a, dict) or not isinstance(b, dict) or prev["boot"] != cur["boot"]:
            continue
        try:
            d_awake = [y - x for x, y in zip(a["awake_ms"], b["awake_ms"])]
            d_sleep = b["asleep_ms"] - a["asleep_ms"]
        except (KeyError, TypeError):
            continue
        if len(d_awake) != 4 or min(d_awake) < 0 or d_sleep < 0:
            continue                                   # 計數歸零（沒換 boot 序號的異常）：這一組不算
        pairs += 1
        tier = [x + y for x, y in zip(tier, d_awake)]
        asleep += d_sleep
        if a.get("vbus") is False and b.get("vbus") is False and "pct" in a and "pct" in b and cur["at"] > prev["at"]:
            drain_pct += a["pct"] - b["pct"]
            drain_s += cur["at"] - prev["at"]
    currents = []
    for r in rows:
        if r.get("power"):
            last = r["power"]
            if isinstance(last.get("current_ma"), (int, float)):
                currents.append(last["current_ma"])
    if pairs == 0 and last is None:
        return None
    total = sum(tier) + asleep
    return {"pairs": pairs, "tier_share": [x / total for x in tier] if total else None, "asleep_share": asleep / total if total else None,
            "awake_ms": tier, "asleep_ms": asleep,
            "drain_pct_per_h": drain_pct / (drain_s / 3600.0) if drain_s >= 600 else None, "battery_hours": drain_s / 3600.0, "last": last,
            "current_ma_avg": (sum(currents) / len(currents)) if currents else None}


def lat_summary(rows, since):
    """視窗內每次 check-in 帶的互動延遲直方圖（woke.power.lat，每筆是自上一次成功回報以來的量，不是累計值）相加，算每個種類、每個階段的 p50／p90／最長。
    視窗內沒有任何一筆帶 lat（韌體沒回報，或這段時間沒有互動）就回 None。"""
    return nodehealth.summarize_lat(r["power"].get("lat") for r in rows if r["at"] >= since and isinstance(r.get("power"), dict))


def lat_why_summary(rows, since):
    """What kind of refresh each interaction of the window caused (woke.power.lat_why, a count since the last report, added up): partial, flash in the middle of use, riding a big update, page's own.
    None when no check-in of the window brought it (older firmware, or no interaction)."""
    return nodehealth.summarize_lat_why(r["power"].get("lat_why") for r in rows if r["at"] >= since and isinstance(r.get("power"), dict))


def fail_causes(rows):
    """[{"code", "count", "avg_ms"}] -> "4x Wi-Fi not found (waited 6.0 s on average), 1x Hub did not answer (waited 5.0 s on average)". The codes are the contract's FailCode."""
    return T("cli.list_sep").join(T("cli.health.sync.cause", n=r["count"], why=word("fail", r["code"]), s=r["avg_ms"] / 1000.0) for r in rows)


def sync_failures(rows, since):
    """The check-ins of the window that carried woke.fail_log: the latest (what the last stretch of failed syncs was before it connected) and the window as a whole. None when none did (older firmware,
    or every sync connected). Each check-in's list is what happened since the one before it (RAM on the device, cleared when reported), so the lists of a window do not overlap."""
    got = [r for r in rows if r["at"] >= since and r.get("fail_log")]
    if not got:
        return None
    last = got[-1]
    entries = last["fail_log"]
    return {"last": {"at": last["at"], "failures": last["failures"] or 0, "shown": len(entries), "causes": nodehealth.summarize_fail_log([entries])},
            "window": {"checkins": len(got), "causes": nodehealth.summarize_fail_log(r["fail_log"] for r in got)}}


def render_sync_failures(sf):
    """「最近 5 次同步沒連上：4 次找不到 Wi-Fi、1 次主機沒回應」；連續失敗的次數比裝置記得的多時，先說連續幾次。"""
    if not sf:
        return []
    last, win = sf["last"], sf["window"]
    n = sum(r["count"] for r in last["causes"] or [])
    head = T("cli.health.sync.last", n=n)
    if last["failures"] > n:
        head = T("cli.health.sync.streak", total=last["failures"], n=n)
    out = [T("cli.health.sync.line", head=head, when=timeline.fmt_time(last["at"]), causes=fail_causes(last["causes"]))]
    total = sum(r["count"] for r in win["causes"] or [])
    if win["checkins"] > 1:
        out.append(T("cli.health.sync.window", n=total, checkins=win["checkins"], causes=fail_causes(win["causes"])))
    return out


def wake_health_of(state_dir, node):
    """這個節點的螢幕排程醒來健康（狀態檔 schedules 裡的 health，由 Hub 的排程 gate 記）：answered／missed／連續 missed／
    最後成功畫面時間，連續 missed 達門檻時附上警示（點名當頁 app，規則和 Hub 同一份 deployschedule.wake_warning）。沒有排程回 []。"""
    try:
        with open(Path(state_dir) / "state.json", encoding="utf-8") as f:
            schedules = (json.load(f).get("schedules") or {})
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for key in sorted(schedules):
        rec = schedules[key]
        if not isinstance(rec, dict) or rec.get("node") != node:
            continue
        h = rec.get("health") or deployschedule.fresh_health()
        out.append({"key": key, "cap": rec.get("cap"), "health": h, "warning": deployschedule.wake_warning(h),
                    "current_app": h.get("streak_app") or (h.get("last_held_reason") or {}).get("current_app")})
    return out


def render_wake_health(wh):
    """深睡螢幕排程的醒來健康幾行；連續 missed 達門檻時明確警示並點名當頁 app（裝置的面板凍在測試卡上就是這條）。"""
    if not wh or not wh.get("schedules"):
        return []
    out = []
    for s in wh["schedules"]:
        h = s.get("health") or {}
        if h.get("last_show_at"):
            last = timeline.fmt_time(h["last_show_at"])
            if h.get("last_show_text"):
                last += T("cli.health.wake.shown_text", app=h.get("last_show_app") or "", text=h["last_show_text"])
            elif h.get("last_show_app"):
                last += T("cli.health.wake.shown", app=h["last_show_app"])
        else:
            last = T("cli.health.wake.never")
        out.append(T("cli.health.wake.line", screen=s["key"], app=s.get("current_app") or T("cli.health.wake.unknown"), answered=h.get("answered") or 0, missed=h.get("missed") or 0,
                     streak=h.get("consecutive_missed") or 0, last=last))
        w = s.get("warning")
        if w:
            held = (w.get("held_reason") or {}).get("reason") or T("cli.health.wake.unknown")
            how = T("cli.health.wake.how_hint") if held.startswith("sleep_hint") else T("cli.health.wake.how_replay")
            shown = T("cli.health.wake.shown_text", app=w.get("last_show_app") or "", text=w["last_show_text"]) if w.get("last_show_text") else T("cli.health.wake.not_known")
            out.append(T("cli.health.wake.warn", app=w.get("app") or T("cli.health.wake.page"), n=w.get("consecutive_missed") or 0, limit=deployschedule.MISSED_WARN_N, how=how, held=held, shown=shown))
    if wh.get("node_missed_last") is not None:
        out.append(T("cli.health.wake.device", last=wh["node_missed_last"], most=wh.get("node_missed_max") or 0, note=T("cli.health.wake.device_note") if wh.get("schedules") else ""))
    return out


def build(state_dir, node, since, now=None):
    """state_dir：Hub 的狀態目錄（trace 在底下的 logs/）；since：視窗開始的 epoch。"""
    from pathlib import Path
    state_dir = Path(state_dir)
    now = time.time() if now is None else now
    files = timeline.trace_files(state_dir / "logs")
    if not files:
        raise HealthError(T("cli.timeline.err.no_trace", dir=state_dir / "logs"))
    cover = timeline.coverage(files)
    rows = timeline.checkins(timeline.node_events(files, node, since - LOOKBACK_S, now))
    if not rows:
        known = timeline.names_seen(files)
        raise HealthError(T("cli.health.err.not_in_trace", node=node, known=T("cli.timeline.err.known", list=T("cli.list_sep").join(known)) if known else ""))
    inwin = [r for r in rows if r["at"] >= since]
    boot_reported = any(r["boot"] is not None for r in inwin)
    res = {"node": node, "since": since, "until": now, "checkins": len(inwin), "boot_reported": boot_reported, "reboots": None,
           "abnormal": 0, "last_abnormal": None, "uptime_s": None, "uptime_online": False, "uptime_since": None,
           "last_seen": rows[-1]["at"], "power": power_summary(rows, since), "lat": lat_summary(rows, since), "lat_why": lat_why_summary(rows, since),
           "sync_failures": sync_failures(rows, since), "ble": ble_of(state_dir, node),
           "wake_health": {"schedules": wake_health_of(state_dir, node),
                           "node_missed_last": rows[-1].get("missed"),
                           "node_missed_max": max((r.get("missed") or 0) for r in inwin) if inwin else None}}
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


def render_power(p):
    if p is None:
        return []
    out = []
    last = p["last"]
    if last:
        bits = ["%d mV" % last["mv"]]
        if "pct" in last:
            bits.append("%d%%" % last["pct"])
        if "vbus" in last:
            bits.append(T("cli.health.power.vbus") if last["vbus"] else T("cli.health.power.battery"))
        if "current_ma" in last:
            bits.append("%d mA" % last["current_ma"])
        out.append(T("cli.health.power.last", list=T("cli.list_sep").join(bits)))
    if p.get("current_ma_avg") is not None:
        out.append(T("cli.health.power.current", ma=p["current_ma_avg"]))
    if p["drain_pct_per_h"] is not None:
        out.append(T("cli.health.power.drain", pct=p["drain_pct_per_h"], h=p["battery_hours"]))
    elif p["pairs"]:
        out.append(T("cli.health.power.too_short"))
    if p["tier_share"] is not None:
        parts = ["%s %.1f%%" % (word("tier", n), s * 100) for n, s in zip(TIERS, p["tier_share"])]
        out.append(T("cli.health.power.time", asleep=p["asleep_share"] * 100, awake=T("cli.list_sep").join(parts)))
    return out


def _width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _pad(text, width, right=False):
    gap = " " * max(0, width - _width(text))
    return gap + text if right else text + gap


def render_lat(lat):
    """互動延遲表：每個種類一列，次數，然後每個階段一格 p50/p90/最長（毫秒）。百分位是直方圖桶的上緣（不超過），最長是實際最長的一次。"""
    if not lat:
        return []
    phases = [p for p in PHASES if any(p in row["phases"] for row in lat)]
    cells = [[word("kind", row["kind"]), str(row["count"])] + [
        "%s/%s/%s" % tuple(row["phases"][p][x] for x in ("p50", "p90", "max")) if p in row["phases"] else "-" for p in phases] for row in lat]
    head = [T("cli.health.lat.kind"), T("cli.health.lat.count")] + [word("phase", p) for p in phases]
    w = [max(_width(line[i]) for line in cells + [head]) for i in range(len(head))]
    out = [T("cli.health.lat.head")]
    for line in [head] + cells:
        out.append("  " + "  ".join(_pad(c, w[i], right=i == 1) for i, c in enumerate(line)).rstrip())
    return out


def render_lat_why(rows):
    """Which refreshes an interaction caused: one row per kind, a cell per class. The "debt" column is the flash in the middle of use."""
    if not rows:
        return []
    cells = [[word("kind", row["kind"]), str(row["total"])] + [str(row[w]) for w in WHYS] for row in rows]
    head = [T("cli.health.lat.kind"), T("cli.health.lat.refreshes")] + [word("why", w) for w in WHYS]
    w = [max(_width(line[i]) for line in cells + [head]) for i in range(len(head))]
    out = [T("cli.health.lat.why_head")]
    for line in [head] + cells:
        out.append("  " + "  ".join(_pad(c, w[i], right=i >= 1) for i, c in enumerate(line)).rstrip())
    return out


def ble_of(state_dir, node):
    """從狀態目錄的 state.json（唯讀）取該裝置的藍牙狀態（規則在 hub/devices.ble_state）；沒有檔、讀不到、沒有這台裝置就是 None。"""
    try:
        with open(Path(state_dir) / "state.json", encoding="utf-8") as f:
            info = (json.load(f).get("nodes") or {}).get(node)
    except (OSError, ValueError, AttributeError):
        return None
    return devices.ble_state(info) if isinstance(info, dict) else None


def render_ble(ble):
    p = (ble or {}).get("ble_problem")
    if not p:
        return []
    return [T("cli.health.ble", text=T("dev.ble.nohint"), why=ble_problem_text({"ble_problem": p}))]


def render(r):
    out = _render(r)
    extra = render_ble(r.get("ble"))
    return out[:1] + extra + out[1:] if extra else out


def _render(r):
    out = []
    period = {"node": r["node"], "since": timeline.fmt_time(r["since"]), "until": timeline.fmt_time(r["until"])}
    if r["checkins"] == 0:
        return [T("cli.health.head_none", last=timeline.fmt_time(r["last_seen"]), **period)]
    out.append(T("cli.health.head", n=r["checkins"], **period))
    out += render_power(r.get("power"))
    out += render_lat(r.get("lat"))
    out += render_lat_why(r.get("lat_why"))
    out += render_sync_failures(r.get("sync_failures"))
    out += render_wake_health(r.get("wake_health"))
    if not r["boot_reported"]:
        out.append(T("cli.health.no_boot"))
        return out
    rb = r["reboots"]
    if rb["total"] == 0:
        out.append(T("cli.health.reboots.none"))
    else:
        line = T("cli.health.reboots.total", n=rb["total"])
        if rb["missed"]:
            line += T("cli.health.reboots.missed", seen=rb["seen"], missed=rb["missed"])
        out.append(line)
        parts = [T("cli.health.reboots.reason", reason=reason_text(k), n=v) for k, v in sorted(rb["by_reason"].items(), key=lambda kv: -kv[1])]
        if rb["missed"]:
            parts.append(T("cli.health.reboots.not_seen", n=rb["missed"]))
        out.append("  " + T("cli.list_sep").join(parts))
    if r["uptime_s"] is not None:
        since = timeline.fmt_time(r["uptime_since"])
        if r["uptime_online"]:
            out.append(T("cli.health.uptime.online", span=timeline.fmt_span(r["uptime_s"]), since=since))
        else:
            out.append(T("cli.health.uptime.offline", span=timeline.fmt_span(r["uptime_s"]), since=since))
    la = r["last_abnormal"]
    if la is None:
        out.append(T("cli.health.abn.none"))
        return out
    out.append(T("cli.health.abn.line", n=r["abnormal"], when=timeline.fmt_time(la["at"]), reset=reason_text(la["reset"])))
    ver = []
    if la["version"]:
        ver.append(T("cli.health.abn.firmware", version=la["version"]))
    if la["slot"]:
        ver.append(T("cli.health.abn.slot", slot=la["slot"]))
    if ver:
        out.append(T("cli.health.abn.at_time", list=T("cli.list_sep").join(ver)))
    if la["conclusion"]:
        out.append(T("cli.health.abn.conclusion", text=la["conclusion"]))
    if la["panic_record"]:
        out.append(T("cli.health.abn.record"))
        out += ["    " + t for t in la["panic_record"]]
        if la["panic_same_image"] is False:
            out.append(T("cli.health.abn.other_image"))
        dec = la["decoded"]
        if isinstance(dec, dict) and dec.get("state") == crashdecode.OK:
            out.append(T("cli.health.abn.decoded"))
            for f in dec["frames"]:
                out.append("      %s  %s %s%s" % (f["addr"], f["func"], short_frame(f), T("cli.health.abn.inlined") if f.get("inlined") else ""))
        else:
            if isinstance(dec, dict):
                out.append(T("cli.health.abn.not_decoded", why=not_decoded(dec, crashdecode.parse_panic(la["panic_record"])["app"])))
            out.append(T("cli.health.abn.by_hand", tool=crashdecode.TOOL))
    elif la["reset"] in nodehealth.DUMP_RESETS:
        out.append(T("cli.health.abn.no_record"))
    t = la["trial"]
    if t:
        out.append(T("cli.health.abn.trial", version=t.get("version") or "?", app=t.get("app") or "?", n=t.get("lines") or 0, omitted=T("cli.health.abn.omitted") if t.get("omitted") else "", file=t.get("file")))
        out += ["    " + x for x in t.get("tail") or []]
    if la["log_note"]:
        out.append("  " + la["log_note"])
    if la["log_before_reboot"]:
        out.append(T("cli.health.abn.log", n=len(la["log_before_reboot"])))
        out += ["    " + t for t in la["log_before_reboot"]]
    return out


def as_json(r):
    iso = lambda t: None if t is None else time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))
    la = r["last_abnormal"]
    return {"node": r["node"], "since": iso(r["since"]), "until": iso(r["until"]), "boot_reported": r["boot_reported"],
            "checkins": r["checkins"], "reboots": r["reboots"], "abnormal": r["abnormal"],
            "last_abnormal": dict(la, at=iso(la["at"])) if la else None,
            "uptime_s": None if r["uptime_s"] is None else round(r["uptime_s"], 1), "uptime_online": r["uptime_online"],
            "uptime_since": iso(r["uptime_since"]), "power": r.get("power"), "lat": r.get("lat"), "lat_why": r.get("lat_why"),
            "sync_failures": r.get("sync_failures"), "ble": r.get("ble"), "wake_health": r.get("wake_health")}


def add_arguments(q):
    q.add_argument("node", help=T("cli.health.h00"))
    q.add_argument("--since", default="24h", metavar=T("cli.health.h01"), help=T("cli.health.h02"))
    q.add_argument("--state-dir", default=None, help=T("cli.health.h03"))


def run(a, state_dir, now=None):
    """印穩定度，回結束碼。state_dir 是已經解析好的狀態目錄；now 只有測試會給（固定日期的假 trace 不能對著真的時鐘看）。"""
    now = time.time() if now is None else now
    try:
        r = build(state_dir, a.node, timeline.parse_time(a.since, now), now)
    except (HealthError, timeline.TimelineError) as e:
        print(T("cli.health.err.head", err=e), file=sys.stderr)
        return 1
    if getattr(a, "json", False):
        print(json.dumps(as_json(r), ensure_ascii=False, indent=2))
    else:
        print("\n".join(render(r)))
    return 0
