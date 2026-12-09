"""裝置除錯模式的 log（Hub 端）：Debug Mode（sys.debug）開著的那次開機，關鍵流程寫進裝置 flash 的除錯區；
Hub 經契約的 sys.debug.log 分頁讀（不清除任何東西），**存好之後**才呼叫 ack_log 讓裝置清掉（比照試開機 log，hub/triallog.py）。
一段＝一次開機（boot）：還在寫（這次開機還沒結束）時裝置回 present=false；下次開機收尾之後才讀得到，Hub 在節點每次連上（node_up）時問。

存放（每個節點一個資料夾 `<狀態目錄>/nodes/<節點名>/`，和 trials.jsonl 同一處）：
  - debug.jsonl：每段的索引（key、時間、boot 序號、行數、檔名、ack 了沒有、最後幾行 tail），由舊到新，每個節點最多 MAX_ENTRIES 段；
  - debug/<key>.log：那一段除錯 log 的全文（文字，一行一行，UTF-8）。key＝`debug-<裝置給的 id 十六進位>-boot<N>`。
不宣告 sys.debug.log 的節點（沒有這個功能的板子、舊韌體）就不問。
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path

MAX_ENTRIES = 20             # 每個節點最多留幾段除錯 log
MAX_PAGES = 24               # 一段最多讀幾頁（一頁最多約 2400 位元組；裝置最多保存 28 KB 內的量）
MAX_BYTES = 96 * 1024        # 一段最多存多少位元組（超過的部分丟掉並標 truncated）
TAIL_LINES = 8               # 索引裡放最後幾行；全文在 log 檔
RPC_TIMEOUT = 15.0


def _dir(state_dir, name):
    from hub import nodehealth          # 延後 import：nodehealth 也要 import 這個檔案
    return nodehealth.node_dir(state_dir, name)


def index_path(state_dir, name):
    return _dir(state_dir, name) / "debug.jsonl"


def log_path(state_dir, name, key):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(key)).lstrip(".") or "_"
    return _dir(state_dir, name) / "debug" / (safe + ".log")


def make_key(debug_id, boot):
    return "debug-%08x-boot%s" % (int(debug_id), re.sub(r"[^0-9]", "", str(boot if boot is not None else "")) or "?")


def read_sessions(state_dir, name):
    """這個節點存過的除錯 log 段索引，由舊到新。沒有檔、壞的行都略過。"""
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
    """某一段除錯 log 的全文（行的 list）；檔案不在（被上限清掉）回 None。"""
    try:
        with open(log_path(state_dir, name, key), encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return None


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
    rows = [r for r in read_sessions(state_dir, name) if r.get("key") != entry["key"]] + [entry]
    for gone in rows[:-max_entries]:
        try:
            log_path(state_dir, name, gone["key"]).unlink()
        except OSError:
            pass
    _write_index(state_dir, name, rows[-max_entries:])


def _update(state_dir, name, key, **fields):
    rows = read_sessions(state_dir, name)
    for r in rows:
        if r.get("key") == key:
            r.update(fields)
            _write_index(state_dir, name, rows)
            return True
    return False


class DebugLogs:
    """讀、存、ack。rpc(node_id, kind, method, args) 與 declares(node_id, kind, method) 由 NodeHealth 給。"""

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
        """向節點讀還沒被 ack 的一段除錯 log，存好、才 ack。回存好的那一筆索引（沒有證據、節點不支援、讀失敗都回 None）。"""
        if not self.declares(nid, "sys.debug", "log"):
            return None
        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:
            try:
                return await self._capture(name, nid, why)
            except Exception as e:  # noqa: BLE001
                self._trace("debug_log %s: %s" % (name, e))
                return None

    async def _call(self, nid, method, args):
        return await self.rpc(nid, "sys.debug", method, args)

    async def _capture(self, name, nid, why):
        try:
            first = await self._call(nid, "log", {"offset": 0})
        except Exception as e:  # noqa: BLE001
            if not str(e).startswith("not_supported"):
                self._trace("debug_log %s: %s" % (name, str(e)[:160]))
            return None
        if not first.get("present") or not isinstance(first.get("id"), int):
            return None
        key = make_key(first["id"], first.get("boot"))
        have = next((r for r in read_sessions(self.dir, name) if r["key"] == key), None)
        if have is not None:                                    # 已經存好了（上一次 ack 失敗）：只補 ack
            if not have.get("acked"):
                await self._ack(nid, name, key, first["id"])
            return next((r for r in read_sessions(self.dir, name) if r["key"] == key), have)
        lines, page, pages, size = list(first.get("lines") or []), first, 1, sum(len(x) + 1 for x in first.get("lines") or [])
        truncated = False
        while page.get("more") and isinstance(page.get("next"), int):
            if pages >= MAX_PAGES or size >= MAX_BYTES:
                truncated = True
                break
            try:
                page = await self._call(nid, "log", {"offset": page["next"]})
            except Exception as e:  # noqa: BLE001 讀到一半失敗：不存、不 ack，證據還在裝置上
                self._trace("debug_log %s page %d: %s" % (name, pages, str(e)[:160]))
                return None
            if not page.get("present") or page.get("id") != first["id"]:
                self._trace("debug_log %s: the log changed while it was being read" % name)
                return None
            more_lines = [str(x) for x in page.get("lines") or []]
            if not more_lines:
                break
            lines += more_lines
            size += sum(len(x) + 1 for x in more_lines)
            pages += 1
        lines = [str(x) for x in lines]
        entry = {"key": key, "at": self.clock(), "node": name, "id": first["id"], "boot": first.get("boot"),
                 "size": first.get("size"), "omitted": first.get("omitted") or 0, "lines": len(lines),
                 "truncated": truncated, "file": "debug/%s" % log_path(self.dir, name, key).name,
                 "tail": lines[-TAIL_LINES:], "acked": False, "why": why}
        text = "".join(x + "\n" for x in lines)
        if len(text.encode("utf-8")) > MAX_BYTES:
            text = text.encode("utf-8")[:MAX_BYTES].decode("utf-8", "ignore")
            entry["truncated"] = True
        await asyncio.get_running_loop().run_in_executor(None, _store, self.dir, name, entry, text, self.max_entries)
        await self._ack(nid, name, key, first["id"])                 # 存好之後才讓裝置清掉
        return next((r for r in read_sessions(self.dir, name) if r["key"] == key), entry)

    async def _ack(self, nid, name, key, debug_id):
        """證據已經存好，現在讓裝置清掉那一段。清不掉不是這一輪的錯：索引標 acked=False，下一次連上再補 ack。"""
        acked = False
        try:
            r = await self._call(nid, "ack_log", {"id": debug_id})
            acked = bool(r.get("ok"))
        except Exception as e:  # noqa: BLE001
            self._trace("ack_log %s: %s" % (name, str(e)[:160]))
        await asyncio.get_running_loop().run_in_executor(None, lambda: _update(self.dir, name, key, acked=acked))
