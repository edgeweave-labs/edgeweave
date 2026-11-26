"""試開機的 log（Hub 端）：新映像試用（還沒被標成有效）時，裝置把這次開機的 log 另外存在自己的 flash（SDK firmware/ew_system/ew_triallog.h）。
沒有 panic 的失敗（連不上 Wi-Fi 或 Hub、軟體重開、斷電、驗證逾時）因此也留得下證據；遠端 log（sys.log）只是 RAM 的環形緩衝，退回的舊版開機幾十行就把新版那段擠掉（2026-11-26 metalio-1 漏了 5765 行）。

證據的主人是裝置：Hub 經契約的 sys.firmware.trial_log 分頁讀（不清除任何東西），**存好之後**才呼叫 ack_trial_log 讓裝置清掉（比照 last_crash／ack_crash，hub/nodehealth.py）。
節點沒宣告 trial_log（沒有這個功能的板子、舊韌體）就不問：呼叫了只會得到 no_such_method。

存放（每個節點一個資料夾 `<狀態目錄>/nodes/<節點名>/`，和 resets.jsonl 同一處）：
  - trials.jsonl：每次試開機一筆索引（key、時間、版本、映像 sha 前綴、怎麼結束的、行數、檔名、ack 了沒有、最後幾行 tail），由舊到新，每個節點最多 MAX_ENTRIES 筆；
  - trials/<key>.log：那一次試開機的 log 全文（文字，一行一行，UTF-8）。內容只在這個檔案一份，索引只放摘要。
key＝`trial-<裝置給的 id 十六進位>-<映像 sha 前綴>`（裝置保證 id 不為 0、每次試開機不同）：同一份證據讀幾次、Hub 重啟都是同一個 key，不會存兩份。

連結方式（只放 key，不複製內容；一個狀態一個主人）：
  - resets.jsonl 的紀錄（nodehealth）若是那次異常開機讀到的：`trial_key`；
  - 韌體的 rejected 記錄（hub/firmware.py 的 ota-status-<節點>.json）：`trial_keys`，是版本等於被退回版本、在推送之後存好的試開機 log 的 key；存好的時間早晚不一定，所以和 crash_keys 一樣：
    記 rejected 時先連已經有的，之後存好的經 hub.trial_hooks 補連。
  - 白話結論由 cli/health.py 擁有（它讀這裡的索引與檔案）。

什麼時候讀：節點每次連上（node_up，宣告了 trial_log 才問；沒有證據時只多一個很小的 RPC）、與異常開機（nodehealth 的 woke 事件）。兩個觸發可能同時來：同一個節點同一時間只讀一次，第二個等第一個做完、看到已經存好就不再讀。
不拖慢事件迴圈：全部是 RPC 的 await；檔案寫入（最多 MAX_BYTES）放到執行緒。
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path

MAX_ENTRIES = 20             # 每個節點最多留幾次試開機
MAX_PAGES = 24               # 一份 log 最多讀幾頁（一頁最多約 2400 位元組；裝置最多保存 28 KB 內的量）
MAX_BYTES = 96 * 1024        # 一份 log 最多存多少位元組（超過的部分丟掉並標 truncated）
TAIL_LINES = 8               # 索引裡放最後幾行（給白話結論與列表用；全文在 log 檔）
RPC_TIMEOUT = 15.0


def _dir(state_dir, name):
    from hub import nodehealth          # 延後 import：nodehealth 也要 import 這個檔案
    return nodehealth.node_dir(state_dir, name)


def index_path(state_dir, name):
    return _dir(state_dir, name) / "trials.jsonl"


def log_path(state_dir, name, key):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(key)).lstrip(".") or "_"
    return _dir(state_dir, name) / "trials" / (safe + ".log")


def make_key(trial_id, app):
    return "trial-%08x-%s" % (int(trial_id), re.sub(r"[^A-Za-z0-9]", "", str(app or ""))[:12] or "unknown")


def read_trials(state_dir, name):
    """這個節點存過的試開機 log 索引，由舊到新。沒有檔、壞的行都略過。"""
    out = []
    try:
        with open(index_path(state_dir, name), encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("key"):
                    out.append(d)
    except OSError:
        pass
    return out


def read_log(state_dir, name, key):
    """某一次試開機的 log 全文（行的 list）；檔案不在（被上限清掉）回 None。"""
    try:
        with open(log_path(state_dir, name, key), encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return None


def latest_since(state_dir, name, since):
    """since 之後存好的最新一筆試開機 log 的索引（沒有回 None）：異常開機的紀錄用它連上同一次連線讀到的試開機 log（讀的是 node_up 的觸發、還是異常開機的觸發，誰先誰後都一樣）。"""
    rows = [r for r in read_trials(state_dir, name) if isinstance(r.get("at"), (int, float)) and r["at"] >= since]
    return rows[-1] if rows else None


def same_version(a, b):
    """兩個版本字串是不是同一版（公告的版號與映像裡的 version 字串可能差一個開頭的 v）。"""
    norm = lambda v: str(v or "").strip().lstrip("vV")  # noqa: E731
    return bool(norm(a)) and norm(a) == norm(b)


def for_version(state_dir, name, version, since=None):
    """版本是 version、而且（有給 since 時）在 since 之後存好的試開機 log 的 key，由舊到新：韌體的 rejected 記錄用它引用。"""
    return [r["key"] for r in read_trials(state_dir, name)
            if same_version(r.get("version"), version) and (since is None or (isinstance(r.get("at"), (int, float)) and r["at"] >= since))]


def _write_index(state_dir, name, rows):
    p = index_path(state_dir, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, p)


def _store(state_dir, name, entry, text, max_entries):
    """存 log 檔與索引（整份檔原子地換掉）；超過上限的舊紀錄連它的 log 檔一起刪。在執行緒裡跑。"""
    lp = log_path(state_dir, name, entry["key"])
    lp.parent.mkdir(parents=True, exist_ok=True)
    tmp = lp.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, lp)
    rows = [r for r in read_trials(state_dir, name) if r.get("key") != entry["key"]] + [entry]
    for gone in rows[:-max_entries]:
        try:
            log_path(state_dir, name, gone["key"]).unlink()
        except OSError:
            pass
    _write_index(state_dir, name, rows[-max_entries:])


def _update(state_dir, name, key, **fields):
    rows = read_trials(state_dir, name)
    for r in rows:
        if r.get("key") == key:
            r.update(fields)
            _write_index(state_dir, name, rows)
            return True
    return False


class TrialLogs:
    """讀、存、ack。rpc(node_id, kind, method, args) 與 declares(node_id, kind, method) 由 NodeHealth 給（同一條 RPC 路、同一個「節點宣告了沒有」的判斷）。"""

    def __init__(self, hub, state_dir, rpc, declares, max_entries=MAX_ENTRIES, clock=None):
        self.hub = hub
        self.dir = Path(state_dir)
        self.rpc, self.declares = rpc, declares
        self.max_entries = max_entries
        self.clock = clock or time.time
        self._locks = {}                 # 節點名 -> asyncio.Lock：同一個節點同一時間只讀一次

    def _trace(self, msg):
        try:
            self.hub.trace.emit("nodehealth_error", error=msg[:200])
        except Exception:  # noqa: BLE001 記錄壞掉不能拖垮 Hub
            pass

    async def capture(self, name, nid, why):
        """向節點讀還沒被 ack 的試開機 log，存好、才 ack。回存好的那一筆索引（沒有證據、節點不支援、讀失敗都回 None）。
        why 只是寫進索引的觸發原因（node_up、abnormal_boot）。證據讀失敗時留在裝置上，下一次連上再讀。"""
        if not self.declares(nid, "sys.firmware", "trial_log"):
            return None
        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:
            try:
                return await self._capture(name, nid, why)
            except Exception as e:  # noqa: BLE001
                self._trace("trial_log %s: %s" % (name, e))
                return None

    async def _call(self, nid, method, args):
        return await self.rpc(nid, "sys.firmware", method, args)

    async def _capture(self, name, nid, why):
        try:
            first = await self._call(nid, "trial_log", {"offset": 0})
        except Exception as e:  # noqa: BLE001
            if not str(e).startswith("not_supported"):
                self._trace("trial_log %s: %s" % (name, str(e)[:160]))
            return None
        if not first.get("present") or not isinstance(first.get("id"), int):
            return None
        key = make_key(first["id"], first.get("app"))
        have = next((r for r in read_trials(self.dir, name) if r["key"] == key), None)
        if have is not None:                                    # 已經存好了（上一次 ack 失敗、或另一個觸發剛做完）：只補 ack
            if not have.get("acked"):
                await self._ack(nid, name, key, first["id"])
            return next((r for r in read_trials(self.dir, name) if r["key"] == key), have)
        lines, page, pages, size = list(first.get("lines") or []), first, 1, sum(len(x) + 1 for x in first.get("lines") or [])
        truncated = False
        while page.get("more") and isinstance(page.get("next"), int):
            if pages >= MAX_PAGES or size >= MAX_BYTES:
                truncated = True
                break
            try:
                page = await self._call(nid, "trial_log", {"offset": page["next"]})
            except Exception as e:  # noqa: BLE001 讀到一半失敗：不存、不 ack，證據還在裝置上
                self._trace("trial_log %s page %d: %s" % (name, pages, str(e)[:160]))
                return None
            if not page.get("present") or page.get("id") != first["id"]:
                self._trace("trial_log %s: the log changed while it was being read" % name)
                return None
            more_lines = [str(x) for x in page.get("lines") or []]
            if not more_lines:
                break
            lines += more_lines
            size += sum(len(x) + 1 for x in more_lines)
            pages += 1
        lines = [str(x) for x in lines]
        status = {}
        try:
            status = await self._call(nid, "status", {})
        except Exception:  # noqa: BLE001 目前跑的版本讀不到就留空
            pass
        entry = {"key": key, "at": self.clock(), "node": name, "id": first["id"], "version": first.get("version") or None, "app": first.get("app") or None,
                 "reset": first.get("reset") or None, "size": first.get("size"), "omitted": first.get("omitted") or 0, "lines": len(lines),
                 "truncated": truncated, "file": "trials/%s" % log_path(self.dir, name, key).name, "tail": lines[-TAIL_LINES:], "acked": False,
                 "running_version": status.get("version"), "slot": status.get("slot"), "why": why}
        text = "".join(x + "\n" for x in lines)
        if len(text.encode("utf-8")) > MAX_BYTES:
            text = text.encode("utf-8")[:MAX_BYTES].decode("utf-8", "ignore")
            entry["truncated"] = True
        await asyncio.get_running_loop().run_in_executor(None, _store, self.dir, name, entry, text, self.max_entries)
        for hook in list(getattr(self.hub, "trial_hooks", ())):      # 存好了：韌體的 rejected 記錄在等它（hub/firmware.py）
            try:
                hook(name, entry)
            except Exception as e:  # noqa: BLE001 別人的 callback 壞了不能讓這一筆紀錄丟掉
                self._trace("trial hook: %s" % str(e)[:160])
        await self._ack(nid, name, key, first["id"])                 # 存好之後才讓裝置清掉
        return next((r for r in read_trials(self.dir, name) if r["key"] == key), entry)

    async def _ack(self, nid, name, key, trial_id):
        """證據已經存好，現在讓裝置清掉那一份。清不掉不是這一輪的錯：證據還在裝置上，索引標 acked＝False 並留一筆 trace，下一次連上再補 ack。"""
        acked = False
        try:
            r = await self._call(nid, "ack_trial_log", {"id": trial_id})
            acked = bool(r.get("ok"))
        except Exception as e:  # noqa: BLE001
            self._trace("ack_trial_log %s: %s" % (name, str(e)[:160]))
        await asyncio.get_running_loop().run_in_executor(None, lambda: _update(self.dir, name, key, acked=acked))

