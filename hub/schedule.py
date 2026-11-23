"""螢幕排程的純邏輯（SPEC-SCREEN-SCHEDULE §1）：時段的解析與驗證、現在是哪個時段、離下一個交界還有幾秒、換頁。
沒有 I/O、沒有全域狀態、不讀時鐘（時間一律由呼叫端給）；執行期的部分（誰在畫、按鍵、重畫）在 hub/deployschedule.py。

時段用本地時間的「時:分」：start 含、end 不含，可以跨午夜（22:00-07:00）。所有時段合起來要剛好蓋滿 24 小時：
有縫、有重疊、有一分鐘沒人管，整份拒絕（不裁切、不夾限）。起點等於終點（07:00-07:00、00:00-24:00）＝整天。

凍結時段（freeze）：時段可以不指定頁面（命令列 `01:00-07:00=freeze`，存成 {"freeze": true, "pages": []}）。這段時間沒有任何 app 可以 show，
螢幕停在最後一張；會睡的節點的下次醒來時間直接夾到時段結束（hub/deployschedule.py）。排程裡至少要有一個有頁面的時段。
"""
import time

DAY = 1440
FREEZE = "freeze"               # 命令列時段的頁面欄寫這個字＝凍結時段（所以它不能當 app 名稱）


class ScheduleError(ValueError):
    """時段設定不合規則；reasons 是給人看的白話原因（逐項）。"""

    def __init__(self, reasons):
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__("；".join(self.reasons))


def parse_clock(text, what="時間"):
    """'07:00' → 420（一天裡的第幾分鐘）。'24:00' 只當終點用（＝1440）。"""
    if not isinstance(text, str):
        raise ScheduleError("%s要寫成 HH:MM，不是 %r" % (what, text))
    parts = text.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() and 1 <= len(p) <= 2 for p in parts):
        raise ScheduleError("%s要寫成 HH:MM（例如 07:00），不是 %r" % (what, text))
    h, m = int(parts[0]), int(parts[1])
    if m > 59 or h > 24 or (h == 24 and m != 0):
        raise ScheduleError("%s %r 不是有效的時間（時 0–23、分 0–59；只有終點可以寫 24:00）" % (what, text))
    return h * 60 + m


def fmt_clock(minute):
    minute %= DAY
    return "%02d:%02d" % (minute // 60, minute % 60)


def slot_length(start, end):
    """分鐘數：[start, end)，可跨午夜；起點＝終點是整天。"""
    return ((end - start) % DAY) or DAY


def parse_slot_spec(text):
    """命令列的 '07:00-22:00=home-panel,status board' → {start, end, pages}；'01:00-07:00=freeze' → {start, end, pages: [], freeze: True}。"""
    if "=" not in text:
        raise ScheduleError("時段要寫成 HH:MM-HH:MM=頁面,頁面（例如 07:00-22:00=home-panel,status board），不是 %r" % text)
    rng, _, pages = text.partition("=")
    if rng.count("-") != 1:
        raise ScheduleError("時段的時間範圍要寫成 HH:MM-HH:MM，不是 %r" % rng)
    a, _, b = rng.partition("-")
    names = [p.strip() for p in pages.split(",") if p.strip()]
    if FREEZE in names:
        if names != [FREEZE]:
            raise ScheduleError("「%s」是凍結時段的保留字，不能和頁面寫在一起，也不能當 app 名稱（%r）" % (FREEZE, text))
        return {"start": a.strip(), "end": b.strip(), "pages": [], "freeze": True}
    return {"start": a.strip(), "end": b.strip(), "pages": names}


def normalize(slots):
    """檢查並整理成標準形：[{start, end, pages, s, e, length}]（依起點排序）。
    違反規則丟 ScheduleError（reasons 逐項列出所有問題，不只第一個）。"""
    problems, out = [], []
    if not isinstance(slots, (list, tuple)) or not slots:
        raise ScheduleError("至少要有一個時段")
    for i, sl in enumerate(slots, 1):
        tag = "第 %d 個時段" % i
        if not isinstance(sl, dict):
            problems.append("%s不是 {start, end, pages}" % tag)
            continue
        try:
            s = parse_clock(sl.get("start"), tag + "的起點")
            e = parse_clock(sl.get("end"), tag + "的終點")
        except ScheduleError as err:
            problems.extend(err.reasons)
            continue
        if s == DAY:
            problems.append("%s的起點不能是 24:00" % tag)
            continue
        if sl.get("freeze") is True:
            if sl.get("pages"):
                problems.append("%s（%s-%s）是凍結時段，不能再列頁面" % (tag, fmt_clock(s), fmt_clock(e)))
                continue
            out.append({"start": fmt_clock(s), "end": "24:00" if e == DAY else fmt_clock(e), "pages": [], "freeze": True,
                        "s": s, "e": e % DAY, "length": slot_length(s, e)})
            continue
        if sl.get("freeze") not in (None, False):
            problems.append("%s（%s-%s）的 freeze 要是 true 或不寫" % (tag, fmt_clock(s), fmt_clock(e)))
            continue
        pages = sl.get("pages")
        if not isinstance(pages, (list, tuple)) or not pages or not all(isinstance(p, str) and p for p in pages):
            problems.append("%s（%s-%s）要列出至少一頁（app 名稱）" % (tag, fmt_clock(s), fmt_clock(e)))
            continue
        if len(set(pages)) != len(pages):
            problems.append("%s（%s-%s）同一個頁面列了不只一次" % (tag, fmt_clock(s), fmt_clock(e)))
            continue
        if FREEZE in pages:
            problems.append("%s（%s-%s）：「%s」是凍結時段的保留字，不能當 app 名稱" % (tag, fmt_clock(s), fmt_clock(e), FREEZE))
            continue
        out.append({"start": fmt_clock(s), "end": "24:00" if e == DAY else fmt_clock(e), "pages": list(pages), "freeze": False,
                    "s": s, "e": e % DAY, "length": slot_length(s, e)})
    if problems:
        raise ScheduleError(problems)
    cover = [0] * DAY
    for sl in out:
        for k in range(sl["length"]):
            cover[(sl["s"] + k) % DAY] += 1
    over = _ranges([m for m in range(DAY) if cover[m] > 1])
    gap = _ranges([m for m in range(DAY) if cover[m] == 0])
    if over:
        problems.append("時段重疊：%s" % "、".join(over))
    if gap:
        problems.append("時段沒有蓋滿 24 小時，沒人管的時間：%s" % "、".join(gap))
    if not problems and all(sl["freeze"] for sl in out):
        problems.append("每個時段都是凍結：至少要有一個時段有頁面，不然螢幕永遠不會更新")
    if problems:
        raise ScheduleError(problems)
    out.sort(key=lambda sl: sl["s"])
    return out


def _ranges(minutes):
    """一串分鐘 → ['HH:MM-HH:MM', …]（連續的合併，跨午夜的接起來）。"""
    if not minutes:
        return []
    runs, start, prev = [], minutes[0], minutes[0]
    for m in minutes[1:]:
        if m != prev + 1:
            runs.append((start, prev + 1))
            start = m
        prev = m
    runs.append((start, prev + 1))
    if len(runs) > 1 and runs[0][0] == 0 and runs[-1][1] == DAY:
        runs[0] = (runs[-1][0], runs[0][1])
        runs.pop()
    return ["%s-%s" % (fmt_clock(a), fmt_clock(b)) for a, b in runs]


def public(slots):
    """存進狀態、回給客戶端的樣子（只留 start、end、pages；凍結時段多一個 freeze＝true，一般時段不帶這個欄位，舊的狀態檔照舊讀得進來）。"""
    return [{"start": s["start"], "end": s["end"], "pages": list(s["pages"]), **({"freeze": True} if s.get("freeze") else {})} for s in slots]


def local_now(epoch, tz_offset_minutes=None):
    """(一天裡的第幾分鐘, 這一分鐘已過幾秒)。tz_offset_minutes＝None 用這台機器的本地時間；測試給固定的偏移。"""
    if tz_offset_minutes is None:
        t = time.localtime(epoch)
        return t.tm_hour * 60 + t.tm_min, t.tm_sec
    t = time.gmtime(epoch + tz_offset_minutes * 60)
    return t.tm_hour * 60 + t.tm_min, t.tm_sec


def slot_index_at(slots, minute):
    """現在（一天裡的第幾分鐘）落在第幾個時段（slots 要是 normalize 的結果）。"""
    for i, sl in enumerate(slots):
        if (minute - sl["s"]) % DAY < sl["length"]:
            return i
    raise ScheduleError("沒有時段蓋到 %s" % fmt_clock(minute))      # normalize 之後不會發生


def seconds_to_boundary(slots, minute, second=0):
    """離目前時段結束（下一個交界）還有幾秒；只有一個時段（整天都同一份）＝None（沒有交界）。"""
    if len(slots) < 2:
        return None
    sl = slots[slot_index_at(slots, minute)]
    left = sl["length"] - (minute - sl["s"]) % DAY
    return left * 60 - second


def clamp_wake(seconds, to_boundary):
    """把 next_wake_seconds 夾在不超過下一個時段交界（至少 1 秒）；沒有交界或沒給就原樣。"""
    if seconds is None or to_boundary is None:
        return seconds
    return max(1, min(int(seconds), int(to_boundary)))


def step_page(index, count, delta):
    """換頁：上一頁／下一頁，頭尾相接。"""
    return (index + delta) % count if count > 0 else 0


def describe(slots, here=None):
    """白話的一行一個時段。here＝目前的時段編號（標「← 現在」）。"""
    return ["%s-%s　%s%s" % (s["start"], s["end"], "凍結（不刷新）" if s.get("freeze") else " → ".join(s["pages"]), "　← 現在" if i == here else "")
            for i, s in enumerate(slots)]
