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
import sys
import time
import unicodedata
from pathlib import Path

from cli import timeline
from cli.lang import T
from cli.mydevices import ble_problem_text
from hub import crashdecode, deployschedule, devices, nodehealth, triallog

LOOKBACK_S = 30 * 86400          # 往視窗之前找基準 check-in 與「這次開機從什麼時候開始」最多看多久
LOG_SHOWN = 10                   # 最近一次異常顯示幾行 log

REASON_ZH = {
    "power_on": "斷電後重新上電", "external": "外部重置", "software": "軟體要求重開機", "panic": "程式當機",
    "int_wdt": "中斷看門狗逾時", "task_wdt": "工作看門狗逾時", "other_wdt": "看門狗逾時", "deep_sleep": "從深睡醒來",
    "brownout": "電壓掉太低", "sdio": "SDIO 重置", "usb": "USB 重置", "jtag": "除錯器重置", "efuse": "efuse 錯誤",
    "pwr_glitch": "電源突波", "cpu_lockup": "CPU 鎖死", "unknown": "原因不明",
}


CAUSE_ZH = {"IllegalInstruction": "執行了不合法的指令", "LoadProhibited": "讀了不能讀的位址", "StoreProhibited": "寫了不能寫的位址", "IntegerDivideByZero": "整數除以零",
            "LoadStoreAlignment": "存取的位址沒有對齊", "InstFetchProhibited": "執行了不能執行的位址", "InstructionFetchError": "取指令出錯", "LoadStoreError": "存取出錯"}
NO_CRASH_RECORD = "沒有當機紀錄（可能是連不上主機、看門狗或斷電）"
CHAIN = 3                    # 一句話裡最多放幾層「檔:行號」
ABORT_FUNCS = ("panic_abort", "esp_system_abort", "__assert_func", "abort")     # 主動中止的處理流程（Xtensa 的 abort 用一條非法指令停下來）：真正的原因在它們的呼叫者


class HealthError(Exception):
    pass


def reason_text(reset):
    z = REASON_ZH.get(reset, str(reset))
    return "%s（%s）" % (z, reset) if reset in nodehealth.ABNORMAL else z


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
        return "重開機原因是 %s，裝置沒有留下當機摘要" % reason_text(entry.get("reset"))
    cause = p["cause_name"] if p["cause_name"] and p["cause_name"] != "cause" else "cause=%s" % p["cause"]
    dec = entry.get("decoded")
    zh = "abort 或 assert 失敗" if aborted(dec) else CAUSE_ZH.get(p["cause_name"])
    text = "%s 當機（%s）" % (p["task"], "%s，%s" % (zh, cause) if zh else cause)
    chain = frame_chain(dec) if isinstance(dec, dict) and dec.get("state") == crashdecode.OK else []
    if chain:
        return "%s，%s" % (text, " ← ".join(chain))
    why = dec.get("reason") if isinstance(dec, dict) else "還沒解碼"
    return "%s，pc=%s（沒有解碼：%s）" % (text, p["pc"] or "?", why or "原因不明")


TRIAL_TAIL = 2               # 一句話裡放試開機 log 的最後幾行
CLIP = 100                   # 一行 log 在一句話裡最多留幾個字


def clip(text, n=CLIP):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def trial_cause(row):
    """一次試開機的 log（hub/triallog.py 存的索引那一筆）→ 一句話：log 最後幾行說了什麼、之後是怎麼結束的（接下來那次開機的重置原因）。沒有當機紀錄時，原因只能從這裡看。"""
    ended = row.get("reset")
    how = "之後以「%s」重開機、被退回舊版" % reason_text(ended) if ended else "之後重開機、被退回舊版（結束的原因裝置不知道）"
    tail = [clip(t) for t in row.get("tail") or [] if str(t).strip()][-TRIAL_TAIL:]
    if not tail:
        return "試開機沒有留下任何 log 行，%s" % how
    return "試開機的 log（共 %d 行）最後是「%s」，%s" % (row.get("lines") or len(tail), "」「".join(tail), how)


def failure_sentence(version, entry, trial=None):
    """韌體更新失敗的一句話。entry 是連上的當機紀錄（沒有就是 None）；trial 是連上的試開機 log（沒有就是 None）。
    有當機摘要就說當機；沒有當機摘要但有試開機 log，就根據 log 說（最後幾行、怎麼結束的），不再只說「沒有當機紀錄」。"""
    v = version or "新版"
    if entry and entry.get("panic"):
        return "%s 開機失敗：%s" % (v, what_crashed(entry))
    if trial:
        return "%s 開機失敗：沒有當機紀錄；%s" % (v, trial_cause(trial))
    return "%s 開機失敗：%s" % (v, what_crashed(entry) if entry else NO_CRASH_RECORD)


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
        sentence = "%s 開機失敗：當機紀錄已被清掉（每個節點最多留 %d 筆）" % (status.get("to") or "新版", nodehealth.MAX_ENTRIES)
    elif tkeys and tpick is None and not (pick and pick.get("panic")):
        sentence = "%s 開機失敗：試開機的 log 已被清掉（每個節點最多留 %d 次）" % (status.get("to") or "新版", triallog.MAX_ENTRIES)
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
        out["log_note"] = "沒有留下重開機前的 log（那時 Hub 還沒開始記錄，或當時讀不到）"
        return out
    out["version"], out["slot"] = entry.get("version"), entry.get("slot")
    out["key"], out["decoded"] = entry.get("key"), entry.get("decoded")
    trial = next((r for r in triallog.read_trials(state_dir, node) if r.get("key") == entry.get("trial_key")), None) if entry.get("trial_key") else None
    out["trial"] = trial
    st = ota_status(state_dir, node)
    if st.get("state") == "rejected" and entry.get("key") in (st.get("crash_keys") or ()):
        out["conclusion"] = failure_sentence(st.get("to"), entry, trial)      # 這一筆就是韌體更新被退回的證據
    elif entry.get("panic"):
        out["conclusion"] = "當機：" + what_crashed(entry)
    elif trial:
        out["conclusion"] = "試開機沒有通過（沒有當機紀錄）：" + trial_cause(trial)
    out["panic_record"] = [_panic_text(t) for t in entry.get("panic") or []]
    out["panic_same_image"] = entry.get("crash_same_image")         # False：當機的是退回前的那一版（節點讀自己的 core dump 回報的）；None：不知道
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


def _panic_text(line):
    """遠端 log 的一行 `W (812) lastpanic: task=ui …` 去掉時間與 tag，只留內容。"""
    return line.split(nodehealth.PANIC_TAG, 1)[-1].strip()


TIER_NAMES = ("時鐘每分鐘", "同步", "使用者", "維護")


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


KIND_ZH = {"tap": "輕點", "key": "按鍵", "swipe": "滑動", "unlock": "解鎖"}
PHASE_ZH = {"draw": "輸入→畫完", "queue": "畫完→刷新開始", "epd": "刷新開始→結束"}


def lat_summary(rows, since):
    """視窗內每次 check-in 帶的互動延遲直方圖（woke.power.lat，每筆是自上一次成功回報以來的量，不是累計值）相加，算每個種類、每個階段的 p50／p90／最長。
    視窗內沒有任何一筆帶 lat（韌體沒回報，或這段時間沒有互動）就回 None。"""
    return nodehealth.summarize_lat(r["power"].get("lat") for r in rows if r["at"] >= since and isinstance(r.get("power"), dict))


def lat_why_summary(rows, since):
    """What kind of refresh each interaction of the window caused (woke.power.lat_why, a count since the last report, added up): partial, flash in the middle of use, riding a big update, page's own.
    None when no check-in of the window brought it (older firmware, or no interaction)."""
    return nodehealth.summarize_lat_why(r["power"].get("lat_why") for r in rows if r["at"] >= since and isinstance(r.get("power"), dict))


# Why a sync did not connect (contract FailCode), in the words of a person who stands in front of the device
FAIL_ZH = {"wifi_no_ap": "找不到 Wi-Fi", "wifi_auth": "Wi-Fi 密碼不對", "no_ip": "連上 Wi-Fi 但沒拿到 IP", "hub_dns": "找不到主機的位址", "hub_refused": "主機拒絕連線",
           "hub_timeout": "主機沒回應", "window_timeout": "同步窗口到了還沒連上", "session": "和主機的連線建不起來", "hub_auth": "主機認證沒過",
           "hub_nak": "主機沒接受裝置的宣告", "link_lost": "連上之後中途斷線", "other": "原因不明"}


def fail_causes(rows):
    """[{"code", "count", "avg_ms"}] -> 「4 次找不到 Wi-Fi（平均等 6.0 秒）、1 次主機沒回應（平均等 5.0 秒）」。"""
    return "、".join("%d 次%s（平均等 %.1f 秒）" % (r["count"], FAIL_ZH.get(r["code"], r["code"]), r["avg_ms"] / 1000.0) for r in rows)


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
    head = "最近 %d 次同步沒連上" % n
    if last["failures"] > n:
        head = "連上之前連續 %d 次同步沒連上，裝置只記得最近 %d 次" % (last["failures"], n)
    out = ["%s（%s 連上）：%s" % (head, timeline.fmt_time(last["at"]), fail_causes(last["causes"]))]
    total = sum(r["count"] for r in win["causes"] or [])
    if win["checkins"] > 1:
        out.append("  這段時間共記到 %d 次沒連上（%d 次 check-in 帶著原因）：%s" % (total, win["checkins"], fail_causes(win["causes"])))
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
            if h.get("last_show_text") or h.get("last_show_app"):
                last += "（%s%s）" % (h.get("last_show_app") or "", ("「%s」" % h["last_show_text"]) if h.get("last_show_text") else "")
        else:
            last = "從未成功畫過"
        out.append("深睡螢幕排程 %s：目前頁面 %s；已回答 %d 次、平台代送 sleep.hint（本來會 missed）%d 次、連續 missed %d 次；最後一次成功畫面：%s。"
                   % (s["key"], s.get("current_app") or "？", h.get("answered") or 0, h.get("missed") or 0,
                      h.get("consecutive_missed") or 0, last))
        w = s.get("warning")
        if w:
            held = (w.get("held_reason") or {}).get("reason") or "？"
            how = "平台已代送 sleep.hint" if held.startswith("sleep_hint") else "平台已重畫最後一張圖（舊圖不是它這次的回答）"
            out.append("警告：%s 已連續 missed %d 次（門檻 %d 次）——它醒來時沒有回答、%s 並記下 held_reason=%s；"
                       "面板停在最後一次成功畫面%s。"
                       "請用 weave deploy status 看它是否真的在跑（host_running／not_running）。"
                       % (w.get("app") or "當頁 app", w.get("consecutive_missed") or 0, deployschedule.MISSED_WARN_N, how, held,
                          ("（%s「%s」）" % (w.get("last_show_app") or "", w["last_show_text"])) if w.get("last_show_text") else "（內容未知）"))
    if wh.get("node_missed_last") is not None:
        out.append("節點回報：最近一次 woke 的 missed=%d，這段時間最高 %d%s。"
                   % (wh["node_missed_last"], wh.get("node_missed_max") or 0,
                      "（平台代送 hint 後節點的 missed 會歸零，所以這裡看不到代答次數，要看上面的計數）" if wh.get("schedules") else ""))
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
            bits.append("有外部供電" if last["vbus"] else "電池供電")
        if "current_ma" in last:
            bits.append("%d mA" % last["current_ma"])
        out.append("電源：最近一次 " + "、".join(bits))
    if p.get("current_ma_avg") is not None:
        out.append("  這段視窗電池電流平均 %.0f mA" % p["current_ma_avg"])
    if p["drain_pct_per_h"] is not None:
        out.append("  電池上每小時掉 %.1f%%（只算沒有外部供電的 %.1f 小時）" % (p["drain_pct_per_h"], p["battery_hours"]))
    elif p["pairs"]:
        out.append("  電池上的資料不到 10 分鐘，算不出每小時掉多少")
    if p["tier_share"] is not None:
        parts = ["%s %.1f%%" % (n, s * 100) for n, s in zip(TIER_NAMES, p["tier_share"])]
        out.append("  時間分配：睡著 %.1f%%；醒著 %s" % (p["asleep_share"] * 100, "、".join(parts)))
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
    phases = [p for p in PHASE_ZH if any(p in row["phases"] for row in lat)]
    cells = [[KIND_ZH.get(row["kind"], row["kind"]), str(row["count"])] + [
        "%s/%s/%s" % tuple(row["phases"][p][x] for x in ("p50", "p90", "max")) if p in row["phases"] else "-" for p in phases] for row in lat]
    head = ["種類", "次數"] + [PHASE_ZH[p] for p in phases]
    w = [max(_width(line[i]) for line in cells + [head]) for i in range(len(head))]
    out = ["互動延遲（毫秒；每格是 p50／p90／最長，p50 與 p90 取直方圖桶的上緣，所以是「不超過」）："]
    for line in [head] + cells:
        out.append("  " + "  ".join(_pad(c, w[i], right=i == 1) for i, c in enumerate(line)).rstrip())
    return out


WHY_ZH = {"partial": "局部", "debt": "使用中多出來的整頁", "piggyback": "搭大更新清殘影", "page": "頁面自己要整頁"}


def render_lat_why(rows):
    """Which refreshes an interaction caused: one row per kind, a cell per class. The "debt" column is the flash in the middle of use."""
    if not rows:
        return []
    whys = list(WHY_ZH)
    cells = [[KIND_ZH.get(row["kind"], row["kind"]), str(row["total"])] + [str(row[w]) for w in whys] for row in rows]
    head = ["種類", "刷新"] + [WHY_ZH[w] for w in whys]
    w = [max(_width(line[i]) for line in cells + [head]) for i in range(len(head))]
    out = ["互動造成的刷新（次數）："]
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
    return ["%s（%s）" % (T("dev.ble.nohint"), ble_problem_text({"ble_problem": p}))]


def render(r):
    out = _render(r)
    extra = render_ble(r.get("ble"))
    return out[:1] + extra + out[1:] if extra else out


def _render(r):
    out = []
    head = "%s：%s 到 %s" % (r["node"], timeline.fmt_time(r["since"]), timeline.fmt_time(r["until"]))
    if r["checkins"] == 0:
        return [head + "，這段時間沒有 check-in（最後一次在 %s）" % timeline.fmt_time(r["last_seen"])]
    out.append(head + "，共 %d 次 check-in" % r["checkins"])
    out += render_power(r.get("power"))
    out += render_lat(r.get("lat"))
    out += render_lat_why(r.get("lat_why"))
    out += render_sync_failures(r.get("sync_failures"))
    out += render_wake_health(r.get("wake_health"))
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
    if la["conclusion"]:
        out.append("  結論：" + la["conclusion"])
    if la["panic_record"]:
        out.append("  當機紀錄（節點重開機後自己讀 core dump 回報，不用接 USB）：")
        out += ["    " + t for t in la["panic_record"]]
        if la["panic_same_image"] is False:
            out.append("    這份紀錄是退回前那一版的（新版開機就當機、bootloader 退回舊版）；上面的韌體版本是現在跑的那一版，不是當機的那一版")
        dec = la["decoded"]
        if isinstance(dec, dict) and dec.get("state") == crashdecode.OK:
            out.append("    解碼（函式 檔案:行號；Hub 用那一版公告時存的 ELF 解的）：")
            for f in dec["frames"]:
                out.append("      %s  %s %s%s" % (f["addr"], f["func"], short_frame(f), "（內聯）" if f.get("inlined") else ""))
        else:
            if isinstance(dec, dict):
                out.append("    沒有解碼：%s" % dec.get("reason"))
            out.append("    解讀：用那個版本建置時留下的 ELF（app 欄是它的 sha256 前綴）跑 xtensa-esp32s3-elf-addr2line -pfiaC -e <ELF> <bt 的位址>")
    elif la["reset"] in nodehealth.DUMP_RESETS:
        out.append("  沒有當機紀錄（這個版本之前的韌體不會留；或 core dump 沒寫成）")
    t = la["trial"]
    if t:
        out.append("  試開機的 log（韌體 %s，映像 %s；裝置在新版試用期間另外存的，不會被遠端 log 擠掉；%d 行%s，全文在 %s）：" % (
            t.get("version") or "?", t.get("app") or "?", t.get("lines") or 0, "，中間有省略" if t.get("omitted") else "", t.get("file")))
        out += ["    " + x for x in t.get("tail") or []]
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
        print("weave device health：%s" % e, file=sys.stderr)
        return 1
    if getattr(a, "json", False):
        print(json.dumps(as_json(r), ensure_ascii=False, indent=2))
    else:
        print("\n".join(render(r)))
    return 0
