"""節點穩定度記錄（Hub 端）：聽每個節點發布的 `node.sleep.woke`（帶 reset／boot），異常的開機原因留下證據。

為什麼有它：節點當機、看門狗重啟、電壓掉太低之後，上一次開機的最後幾行 log 還留在它的 RTC 記憶體裡（sys.log，重開機不清）；
但下一次開機之後會被新的 log 一路往上擠。所以這裡在 Hub 第一次看到「這一次開機的原因是異常」的那一刻，把上一次開機的尾巴讀走、
連同韌體版本與槽一起存進 `<狀態目錄>/nodes/<節點名>/resets.jsonl`；`weave device health`（cli/health.py）再把它和 trace 裡的
woke 事件拼起來。

不開第二套事件或 log：資料來源只有既有的 woke 數據點（reset、boot）、Molt 的遠端 log（sys.log.tail）與 sys.firmware.status。
同一個（節點、boot）只處理一次（Hub 重啟後也一樣：先讀 resets.jsonl 裡已經有的 boot）。每個節點最多留 MAX_ENTRIES 筆。
正常的開機原因（power_on、software、deep_sleep、external、usb…）不讀 log：重開機次數 `weave device health` 直接從 trace 算。

當機本身的輸出（回溯）不會進遠端 log（panic 直接寫硬體）。裝置端的辦法是 core dump：當機時寫進 flash，下一次開機第一件事把摘要（當機的 task、例外原因、PC、回溯位址）
用 tag `lastpanic` 寫進遠端 log（firmware/idf/metalio/main/panic_main.cpp、firmware/ew_system/panic_record.c）；這些行在開機分隔行「之後」，
所以和重開機前的尾巴分開收：`entry["panic"]`。`weave device health` 顯示它們。
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path

ABNORMAL = ("panic", "int_wdt", "task_wdt", "other_wdt", "brownout", "cpu_lockup", "pwr_glitch")
MAX_ENTRIES = 200            # 每個節點最多留幾筆
LOG_LINES = 40               # sys.log.tail 單次上限（和契約、node_core 一樣）
MAX_PAGES = 4                # 找不到本次開機的分隔行時，從最舊的往後最多再讀幾頁（每頁 40 行）
RPC_TIMEOUT = 15.0
BOOT_LINE = "=== boot #%d "  # 每次開機的第一行：`=== boot #N reset=<原因> kept=<保留的行數> ===`（契約 sys.log 的說明）
PANIC_TAG = " lastpanic: "    # 節點開機時寫的上一次當機摘要，每行形如 `W (812) lastpanic: task=ui cause=28 …`（panic_main.cpp）
MAX_PANIC_LINES = 8


def node_dir(state_dir, name):
    """<狀態目錄>/nodes/<節點名>；名字只留安全字元，不讓它跳出狀態目錄。"""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name)).lstrip(".") or "_"
    return Path(state_dir) / "nodes" / safe


def resets_path(state_dir, name):
    return node_dir(state_dir, name) / "resets.jsonl"


def read_resets(state_dir, name):
    """這個節點留下的異常重開機紀錄，由舊到新。沒有檔、壞的行都略過。"""
    out = []
    try:
        with open(resets_path(state_dir, name), encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def boot_key(boot, boot_id):
    """同一次開機的身分：韌體回報的 boot 序號；舊韌體沒有就用這次連線的 boot_id（至少同一次連線不會重讀）。"""
    return "boot-%s" % boot if isinstance(boot, int) else "conn-%s" % boot_id


class NodeHealth:
    def __init__(self, hub, state_dir, rpc_timeout=RPC_TIMEOUT, max_entries=MAX_ENTRIES):
        from hub.firmware import _Caller
        self.hub = hub
        self.dir = Path(state_dir)
        self.rpc_timeout = rpc_timeout
        self.max_entries = max_entries
        self._seen = {}              # 節點名 -> 已處理過的 boot key
        self._tasks = set()
        self._caller = _Caller(hub, "hub-nodehealth")        # 和 FirmwareManager 同一種內部端點，RPC 走一樣的 Hub 檢查點
        hub.register_app(self._caller)
        hub.trace.listeners.append(self.on_event)

    # ---- 聽 woke

    def on_event(self, rec):
        """trace 的每一筆新事件都會進來（Hub 的 emit 不會替我們擋例外，所以這裡一律吞掉）。"""
        try:
            if rec.get("ev") != "publish" or rec.get("data") != "woke" or rec.get("status") != "ACCEPTED":
                return
            v = rec.get("value")
            if not isinstance(v, dict) or v.get("reset") not in ABNORMAL:
                return
            loop = asyncio.get_running_loop()
            name, nid = rec.get("name"), int(str(rec.get("node_id")), 16)
            reg = self.hub.registry.get(nid)
            key = boot_key(v.get("boot"), getattr(reg, "boot_id", None))
            seen = self._seen_for(name)
            if key in seen:
                return
            seen.add(key)
            t = loop.create_task(self._capture(name, nid, v, key))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        except Exception as e:  # noqa: BLE001 記錄壞掉不能拖垮 Hub
            try:
                self.hub.trace.emit("nodehealth_error", error=str(e)[:200])
            except Exception:  # noqa: BLE001
                pass

    async def idle(self):
        """等所有進行中的記錄做完（測試用）。"""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _seen_for(self, name):
        if name not in self._seen:
            self._seen[name] = {r["key"] for r in read_resets(self.dir, name) if "key" in r}
        return self._seen[name]

    # ---- 讀證據

    async def rpc(self, node_id, kind, method, args):
        """經 Hub 對節點的某個能力發 RPC（和 FirmwareManager 同一條路）。"""
        reg = self.hub.registry.get(node_id)
        decl = next((d for d in (getattr(reg, "caps", None) or []) if d["kind"] == kind), None)
        if decl is None:
            raise RuntimeError("節點沒有 %s 能力" % kind)
        return await self._caller.call(node_id, decl["id"], method, args, timeout=self.rpc_timeout)

    async def _capture(self, name, nid, woke, key):
        entry = {"at": time.time(), "node": name, "key": key, "reset": woke.get("reset"), "boot": woke.get("boot"),
                 "reason": woke.get("reason"), "version": None, "slot": None, "log": [], "boot_line_found": False,
                 "panic": [], "log_error": None}
        try:
            fw = await self.rpc(nid, "sys.firmware", "status", {})
            entry["version"], entry["slot"] = fw.get("version"), fw.get("slot")
        except Exception:  # noqa: BLE001 沒有 sys.firmware（或節點剛睡）：版本留空，log 照讀
            pass
        try:
            entry["log"], entry["boot_line_found"], entry["panic"] = await self._read_pre_boot_log(nid, woke.get("boot"))
        except Exception as e:  # noqa: BLE001 節點離線、沒有 sys.log：留下「發生過」和原因，不重試
            entry["log_error"] = str(e)[:200]
        self._append(name, entry)

    async def _read_pre_boot_log(self, nid, boot):
        """回 (最多 40 行, 有沒有找到本次開機的分隔行, 節點開機後自己報的上一次當機摘要)。
        先讀最後 40 行（一次 RPC）：找到本次的分隔行就取到它為止——它之後是新一次開機自己的行，之前才是當機前的尾巴。
        新開機已經寫了超過 40 行、分隔行被擠出視窗時，從最舊的往後讀（最多 MAX_PAGES 頁），讀到分隔行就停。"""
        marker = (BOOT_LINE % boot) if isinstance(boot, int) else None
        r = await self.rpc(nid, "sys.log", "tail", {"after": -1, "epoch": 0, "lines": LOG_LINES})
        texts = [l["text"] for l in r.get("lines", [])]
        cut = _find_marker(texts, marker)
        if cut is not None:
            return texts[:cut + 1], True, _panic_lines(texts[cut + 1:])
        if marker is None:
            return texts, False, []
        window, after, epoch = [], 0, 0
        for _ in range(MAX_PAGES):
            r = await self.rpc(nid, "sys.log", "tail", {"after": after, "epoch": epoch, "lines": LOG_LINES})
            window += [l["text"] for l in r.get("lines", [])]
            cut = _find_marker(window, marker)
            if cut is not None:
                return window[:cut + 1][-LOG_LINES:], True, _panic_lines(window[cut + 1:])
            window = window[-LOG_LINES:]
            if not r.get("more") or not r.get("lines"):
                break
            after, epoch = r["next"], r["epoch"]
        return texts, False, []

    # ---- 存

    def _append(self, name, entry):
        rows = read_resets(self.dir, name) + [entry]
        rows = rows[-self.max_entries:]
        p = resets_path(self.dir, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        os.replace(tmp, p)


def _panic_lines(texts):
    """開機分隔行之後、節點自己寫的上一次當機摘要（tag lastpanic）；只收最前面的 MAX_PANIC_LINES 行（摘要在開機第一件事寫，緊接在分隔行後面）。"""
    return [t for t in texts if PANIC_TAG in t][:MAX_PANIC_LINES]


def _find_marker(texts, marker):
    """最後一個以 marker 開頭的行的位置；沒有就 None。"""
    if marker is None:
        return None
    for i in range(len(texts) - 1, -1, -1):
        if texts[i].startswith(marker):
            return i
    return None
