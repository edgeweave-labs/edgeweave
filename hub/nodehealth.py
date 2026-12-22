"""節點穩定度記錄（Hub 端）：聽每個節點發布的 `node.sleep.woke`（帶 reset／boot），異常的開機原因留下證據。

為什麼有它：節點當機、看門狗重啟、電壓掉太低之後，上一次開機的最後幾行 log 還留在它的 RTC 記憶體裡（sys.log，重開機不清）；
但下一次開機之後會被新的 log 一路往上擠。所以這裡在 Hub 第一次看到「這一次開機的原因是異常」的那一刻，把上一次開機的尾巴讀走、
連同韌體版本與槽一起存進 `<狀態目錄>/nodes/<節點名>/resets.jsonl`；`weave device health`（cli/health.py）再把它和 trace 裡的
woke 事件拼起來。

互動延遲（woke.power.lat，契約 PowerRecord.lat）：節點每次 check-in 帶「自上一次成功回報以來」的直方圖（不是累計值），Hub 不另存、也不讀節點的 log：
trace 裡 woke 事件的 value 就帶著它（通過契約驗證的整個值都進 trace），`weave device health` 把視窗內各筆的直方圖相加、再算百分位（lat_percentile、summarize_lat 是純函式，
在這個檔案；百分位不能相加，所以節點只送直方圖）。桶界讀契約的 [latency]，不抄數字。

不開第二套事件或 log：資料來源只有既有的 woke 數據點（reset、boot）、Molt 的遠端 log（sys.log.tail）與 sys.firmware.status。
同一個（節點、開機）只處理一次（Hub 重啟後也一樣：先讀 resets.jsonl 裡已經有的 key）。「同一次開機」的身分見 boot_key：boot 序號會歸零重複，所以不能單獨當身分。每個節點最多留 MAX_ENTRIES 筆。
正常的開機原因（power_on、software、deep_sleep、external、usb…）不讀 log：重開機次數 `weave device health` 直接從 trace 算。

當機本身的輸出（回溯）不會進遠端 log（panic 直接寫硬體）。裝置端的辦法是 core dump：當機時寫進 flash 的 coredump 分區。**證據的主人是裝置**：那份 dump 留到 Hub 存好為止，
Hub 經契約的 sys.firmware.last_crash 讀摘要（當機的 task、例外原因、PC、回溯位址、映像的 sha 前綴；每次都從分區重新解析，讀不清除任何東西），寫進 resets.jsonl 的 `panic`
（文字行）之後才呼叫 ack_crash（帶摘要的 id）讓裝置清掉。不靠遠端 log：開機前段的 log 會被後來的 Wi-Fi 的行擠出視窗，Hub 約 20 秒後才讀，摘要早就不見（metalio-1 v0.2.28 當機那次）。
節點沒宣告 last_crash（舊韌體、沒有 core dump 的板子）或回 not_supported：維持舊辦法，從開機分隔行「之後」找節點開機時自己寫進遠端 log 的 `lastpanic` 行
（firmware/idf/metalio/main/panic_main.cpp 開機時仍會寫一份給接 USB 的人看）。兩種都分開存在 `entry["panic"]`，`entry["panic_source"]` 說是哪一種（device／log）；
`weave device health` 顯示它們。存好、ack 之後，Hub 在背景執行緒把 pc 與回溯位址解成函式、檔案、行號，寫進同一筆紀錄的 `decoded`（hub/crashdecode.py：用摘要的 app sha 找公告時存的那一版 ELF；找不到 ELF 或 addr2line 就在 decoded 說原因、位址照留）。
紀錄存好時也呼叫 hub.crash_hooks：韌體的 rejected 記錄（hub/firmware.py）用 key 引用這一筆。ack 沒成功時證據還在裝置上、紀錄裡 `panic_acked` 是 False（下一次當機會由新的一份取代它）。只有會留 core dump 的重置原因（DUMP_RESETS）才去讀：
電壓掉太低之類不經過 panic 處理，裝置上留著的 dump 若有也是更早的一次，不能算在這一次頭上。

沒有 panic 的失敗（連不上 Wi-Fi 或 Hub、軟體重開、斷電、驗證逾時）沒有 core dump，遠端 log 又很快被擠掉：新映像試用期間裝置另外把這次開機的 log 存進 flash，Hub 經 sys.firmware.trial_log 讀、
存好才 ack_trial_log（hub/triallog.py 擁有讀、存、ack 與存放的格式；這裡只決定「什麼時候讀」）：節點每次連上（node_up，宣告了 trial_log 才問）與每次異常開機。
異常開機那一筆紀錄的 `trial_key` 引用同一次開機讀到的試開機 log（只放 key，內容在 trials/<key>.log 一份）。
"""
import asyncio
import json
import re
import time
from pathlib import Path

import contract
from hub import crashdecode, debuglog, triallog
from hub.storage import write_file

ABNORMAL = ("panic", "int_wdt", "task_wdt", "other_wdt", "brownout", "cpu_lockup", "pwr_glitch")
DUMP_RESETS = ("panic", "int_wdt", "task_wdt", "other_wdt")      # 經過 panic 處理、會寫 core dump 的重置原因（其餘的異常原因沒有 dump 可讀）
MAX_ENTRIES = 200            # 每個節點最多留幾筆
LOG_LINES = 40               # sys.log.tail 單次上限（和契約、node_core 一樣）
MAX_PAGES = 4                # 找不到本次開機的分隔行時，從最舊的往後最多再讀幾頁（每頁 40 行）
RPC_TIMEOUT = 15.0
BOOT_LINE = "=== boot #%d "  # 每次開機的第一行：`=== boot #N reset=<原因> kept=<保留的行數> ===`（契約 sys.log 的說明）
PANIC_TAG = " lastpanic: "    # 節點開機時寫的上一次當機摘要，每行形如 `W (812) lastpanic: task=ui cause=28 …`（panic_main.cpp）
MAX_PANIC_LINES = 8
NO_CAP = "節點沒有 %s 能力"     # stored in resets.jsonl (log_error); cli/health.py puts it into the reader's language, so a reworded text has to stay readable there
TRIAL_LINK_S = 120.0         # 異常開機的紀錄連上這麼久之內存好的試開機 log（同一次連線讀到的）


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


def boot_key(boot, epoch, conn_id):
    """同一次開機的身分。能唯一識別一次開機的只有節點 log 緩衝的 epoch（契約 sys.log：每次開機不同、不為 0；節點開機時用亂數產生）：
    boot 序號在裝置斷電後歸 1 重新數，同一個序號會在不同次開機出現（metalio-1 的 resets.jsonl 就有相隔數週的兩個 boot-5），所以 key＝序號＋epoch，形如 "boot-5/e1a2b3c4"。
    registry 的 boot_id 不能用：它是節點每一輪（每次連線）重新產生的，同一次開機的每次 check-in 都不同。
    讀不到 epoch（沒有 sys.log、節點剛睡、舊韌體）就退到這次連線的 boot_id：寧可多記一筆，也不要漏記一次當機（當機回溯報一次就被裝置清掉，漏了就沒了）。
    節點根本沒有 sys.log 能力（conn_id 給 None）：永遠讀不到 epoch、也沒有 log 可救，每一輪都記一筆只會洗掉別的紀錄，所以只用序號（舊格式 "boot-5"）。
    舊格式（只有 "boot-5"，沒有 "/"）的紀錄照樣讀得進來，只是不會再和新 key 比對。"""
    n = "boot-%s" % boot if isinstance(boot, int) else "boot-?"
    if isinstance(epoch, int) and epoch > 0:
        return "%s/e%08x" % (n, epoch)
    return n if conn_id is None else "%s/conn-%s" % (n, conn_id)


class NodeHealth:
    def __init__(self, hub, state_dir, rpc_timeout=RPC_TIMEOUT, max_entries=MAX_ENTRIES, firmware_dir=None, addr2line=None, decode_runner=None):
        """firmware_dir：公告與符號檔（symbols/）的資料夾，預設 <狀態目錄>/firmware。addr2line、decode_runner：解碼用的工具路徑與執行方式（測試給假的；預設照設定找）。"""
        from hub.firmware import _Caller
        self.hub = hub
        self.dir = Path(state_dir)
        self.firmware_dir = Path(firmware_dir) if firmware_dir else self.dir / "firmware"
        self.addr2line, self.decode_runner = addr2line, decode_runner
        self.rpc_timeout = rpc_timeout
        self.max_entries = max_entries
        self._seen = {}              # 節點名 -> 已處理過的 boot key
        self._working = set()        # 正在處理的（節點名, boot 序號）：同一次開機的 woke 一輪接一輪來，前一個還沒查完就不重複查
        self._tasks = set()
        self._caller = _Caller(hub, "hub-nodehealth")        # 和 FirmwareManager 同一種內部端點，RPC 走一樣的 Hub 檢查點
        hub.register_app(self._caller)
        hub.trace.listeners.append(self.on_event)
        self.triallogs = triallog.TrialLogs(hub, self.dir, self.rpc, self._declares)
        self.debuglogs = debuglog.DebugLogs(hub, self.dir, self.rpc, self._declares)
        hooks = getattr(hub, "node_up_hooks", None)
        if hooks is not None:                                  # 試開機的 log 在節點連上時問（沒有這個 hook 的簡化 hub：只剩異常開機那個觸發）
            hooks.append(self._on_node_up)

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
            work = (name, v.get("boot"))
            if work in self._working:
                return
            self._working.add(work)
            t = loop.create_task(self._capture(name, nid, v, work))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        except Exception as e:  # noqa: BLE001 記錄壞掉不能拖垮 Hub
            try:
                self.hub.trace.emit("nodehealth_error", error=str(e)[:200])
            except Exception:  # noqa: BLE001
                pass

    def _on_node_up(self, ep, manifest):
        """節點連上了：它若宣告了 trial_log，問一下有沒有還沒 ack 的試開機 log（新映像試用沒通過、退回舊版之後才會有；沒有時只多一個很小的 RPC）。"""
        try:
            loop = asyncio.get_running_loop()
            t = loop.create_task(self.triallogs.capture(ep.name, ep.node_id, "node_up"))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
            t2 = loop.create_task(self.debuglogs.capture(ep.name, ep.node_id, "node_up"))
            self._tasks.add(t2)
            t2.add_done_callback(self._tasks.discard)
        except Exception as e:  # noqa: BLE001 記錄壞掉不能拖垮 Hub
            try:
                self.hub.trace.emit("nodehealth_error", error=str(e)[:200])
            except Exception:  # noqa: BLE001
                pass

    async def idle(self):
        """等所有進行中的記錄做完（測試用）。"""
        while going := [t for t in self._tasks if not t.done()]:      # one that ended leaves the set a turn of the loop later
            await asyncio.gather(*going, return_exceptions=True)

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
            raise RuntimeError(NO_CAP % kind)
        return await self._caller.call(node_id, decl["id"], method, args, timeout=self.rpc_timeout)

    async def _epoch(self, nid):
        """節點 log 緩衝的 epoch（這次開機的身分）；讀不到回 None。只問一行：每個異常 check-in 都會問一次，要便宜。"""
        try:
            r = await self.rpc(nid, "sys.log", "tail", {"after": -1, "epoch": 0, "lines": 1})
        except Exception:  # noqa: BLE001 沒有 sys.log、節點剛睡：key 退回連線 id
            return None
        e = r.get("epoch")
        return e if isinstance(e, int) else None

    async def _capture(self, name, nid, woke, work):
        try:
            reg = self.hub.registry.get(nid)
            has_log = any(d["kind"] == "sys.log" for d in (getattr(reg, "caps", None) or []))
            key = boot_key(woke.get("boot"), await self._epoch(nid), getattr(reg, "boot_id", "") if has_log else None)
            seen = self._seen_for(name)
            if key in seen:
                return                                  # 這一次開機已經記過了（同一次開機的下一輪 check-in、Hub 重啟）
            seen.add(key)
            entry = {"at": time.time(), "node": name, "key": key, "reset": woke.get("reset"), "boot": woke.get("boot"),
                     "reason": woke.get("reason"), "version": None, "slot": None, "log": [], "boot_line_found": False,
                     "panic": [], "panic_source": None, "log_error": None}
            try:
                fw = await self.rpc(nid, "sys.firmware", "status", {})
                entry["version"], entry["slot"] = fw.get("version"), fw.get("slot")
            except Exception:  # noqa: BLE001 沒有 sys.firmware（或節點剛睡）：版本留空，log 照讀
                pass
            crash = await self._read_crash(nid, entry)                 # 證據先讀（還留在裝置上，什麼都沒清）；存好之後才 ack
            log_panic = []
            try:
                entry["log"], entry["boot_line_found"], log_panic = await self._read_pre_boot_log(nid, woke.get("boot"))
            except Exception as e:  # noqa: BLE001 節點離線、沒有 sys.log：留下「發生過」和原因，不重試
                entry["log_error"] = str(e)[:200]
            if crash is None:                                         # 節點沒有這個方法（舊韌體）、不支援或這次讀失敗：舊辦法，節點開機時寫進 log 的行
                entry["panic"] = log_panic
                entry["panic_source"] = "log" if log_panic else None
            await self._append(name, entry)
            for hook in list(getattr(self.hub, "crash_hooks", ())):      # 紀錄存好了：韌體的 rejected 記錄在等它（hub/firmware.py）
                try:
                    hook(name, entry)
                except Exception as e:  # noqa: BLE001 別人的 callback 壞了不能讓這一筆紀錄丟掉
                    self.hub.trace.emit("nodehealth_error", error="crash hook: %s" % str(e)[:160])
            if crash is not None and crash.get("present"):
                await self._ack_crash(nid, name, key, crash["id"])
            trial = await self.triallogs.capture(name, nid, "abnormal_boot")      # 沒有 panic 的失敗也留得下證據：這次開機若是退回舊版，裝置上有新版試開機的 log
            if trial is None:                                                      # 同一次連線 node_up 的觸發已經讀走了：連上那一筆（只放 key）
                trial = triallog.latest_since(self.dir, name, entry["at"] - TRIAL_LINK_S)
            if trial is not None:
                await self._update(name, key, trial_key=trial["key"])
            if entry["panic"]:
                await self._decode(name, key, entry["panic"])        # ack 之後才解碼：解碼慢（外部程式）也不能拖住證據的交接
        except Exception as e:  # noqa: BLE001 記錄壞掉不能拖垮 Hub
            self.hub.trace.emit("nodehealth_error", error=str(e)[:200])
        finally:
            self._working.discard(work)

    def _declares(self, nid, kind, method):
        """節點的宣告裡這個能力有沒有這個方法（沒宣告的舊韌體不呼叫：呼叫了只會得到 no_such_method）。"""
        reg = self.hub.registry.get(nid)
        decl = next((d for d in (getattr(reg, "caps", None) or []) if d["kind"] == kind), None)
        return decl is not None and method in (decl.get("methods") or ())

    async def _read_crash(self, nid, entry):
        """向節點讀還沒 ack 的當機證據（sys.firmware.last_crash）。回節點的答覆（dict，present 為 True 時 entry 已填好 panic、panic_source、crash_id、crash_same_image）；
        節點沒宣告這個方法、回 not_supported、或這次讀失敗（失敗的原因記在 entry["panic_error"]）都回 None：呼叫者退回舊辦法。證據留在裝置上，下一次異常開機還讀得到。"""
        if entry["reset"] not in DUMP_RESETS or not self._declares(nid, "sys.firmware", "last_crash"):
            return None
        try:
            r = await self.rpc(nid, "sys.firmware", "last_crash", {})
        except Exception as e:  # noqa: BLE001
            if not str(e).startswith("not_supported"):
                entry["panic_error"] = str(e)[:200]
            return None
        entry["panic_source"] = "device"
        if r.get("present") and isinstance(r.get("id"), int) and isinstance(r.get("lines"), list):
            entry["panic"] = [str(x) for x in r["lines"]][:MAX_PANIC_LINES]
            entry["crash_id"] = r["id"]
            if isinstance(r.get("same_image"), bool):
                entry["crash_same_image"] = r["same_image"]       # False：當機的是別的映像（新版當機、bootloader 退回舊版），entry 的 version／slot 是現在跑的那一版
            return r
        return {"present": False}

    async def _decode(self, name, key, panic):
        """把當機摘要的位址解成函式與行號，寫進同一筆紀錄的 decoded。工具是外部程式（對 17 MB 的 ELF 要幾秒）：在背景執行緒跑，不佔住 Hub 的事件迴圈。
        找不到 ELF 或工具時 decoded.state／reason 說原因，位址仍在 panic 裡。"""
        try:
            loop = asyncio.get_running_loop()
            decoded = await loop.run_in_executor(None, lambda: crashdecode.decode_panic(self.firmware_dir, panic, tool=self.addr2line, runner=self.decode_runner))
        except Exception as e:  # noqa: BLE001
            decoded = {"state": crashdecode.FAILED, "reason": crashdecode.FAILED_WHY % str(e)[:200], "frames": []}
        await self._update(name, key, decoded=decoded)

    async def _ack_crash(self, nid, name, key, crash_id):
        """證據已經存進 resets.jsonl，現在讓裝置清掉那一份。清不掉不是這一輪的錯：證據還在裝置上，紀錄標 panic_acked＝False 並留一筆 trace。"""
        acked = False
        try:
            await self.rpc(nid, "sys.firmware", "ack_crash", {"id": crash_id})
            acked = True
        except Exception as e:  # noqa: BLE001
            self.hub.trace.emit("nodehealth_error", error="ack_crash %s: %s" % (name, str(e)[:160]))
        await self._update(name, key, panic_acked=acked)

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

    async def _append(self, name, entry):
        """Returns when the record is on the disk: only then may the device drop its evidence."""
        await self.hub.storage.run(_append, self.dir, name, entry, self.max_entries)

    async def _update(self, name, key, **fields):
        """把這個 key 的那一筆補上幾個欄位（整份檔原子地換掉）。找不到（被上限擠掉）就算了。"""
        await self.hub.storage.run(_update, self.dir, name, key, fields)


def _write_rows(state_dir, name, rows):
    write_file(resets_path(state_dir, name), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def _append(state_dir, name, entry, max_entries):
    _write_rows(state_dir, name, (read_resets(state_dir, name) + [entry])[-max_entries:])


def _update(state_dir, name, key, fields):
    rows = read_resets(state_dir, name)
    for r in rows:
        if r.get("key") == key:
            r.update(fields)
            _write_rows(state_dir, name, rows)
            return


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


# ---- 互動延遲（PowerRecord.lat）的合併與百分位：純函式，不讀檔、不連 Hub

def lat_bounds():
    """直方圖的桶界（毫秒，契約 [latency] bounds_ms）：第 i 桶是 [bounds[i-1], bounds[i])，最後一桶（共 len+1 桶）沒有上界。"""
    return list(contract.base()["latency"]["bounds_ms"])


def lat_percentile(hist, max_ms, q, bounds=None):
    """直方圖的第 q 百分位（q 為 1 到 100 的整數；最近順位法：第 ceil(n*q/100) 個樣本所在的桶）。
    回傳那一桶的上緣（毫秒），不超過 max_ms；最後一桶沒有上緣，回 max_ms。所以它是「不超過」的值，解析度是桶的寬度；沒有樣本回 None。"""
    bounds = lat_bounds() if bounds is None else bounds
    n = sum(hist)
    if n <= 0:
        return None
    rank = max(1, -(-n * q // 100))
    seen = 0
    for i, c in enumerate(hist):
        seen += c
        if seen >= rank:
            return max_ms if i >= len(bounds) else min(bounds[i], max_ms)
    return max_ms


def merge_lat(lats):
    """把很多筆 PowerRecord.lat（list<LatEntry>；None 略過）相加：{(kind, phase): {"hist": [...], "max": n}}。
    種類或階段不在契約裡、桶數對不上、有負數的條目整筆略過（節點與 Hub 的契約版本不同時不會讓 health 壞掉）。"""
    c = contract.base()
    kinds, phases, nb = c["enums"]["LatKind"], c["enums"]["LatPhase"], len(c["latency"]["bounds_ms"]) + 1
    out = {}
    for lat in lats:
        for e in lat if isinstance(lat, list) else ():
            try:
                kind, phase, hist, mx = e["kind"], e["phase"], list(e["hist"]), int(e["max"])
            except (KeyError, TypeError, ValueError):
                continue
            if kind not in kinds or phase not in phases or len(hist) != nb or min(hist) < 0 or mx < 0:
                continue
            cur = out.setdefault((kind, phase), {"hist": [0] * nb, "max": 0})
            cur["hist"] = [a + b for a, b in zip(cur["hist"], hist)]
            cur["max"] = max(cur["max"], mx)
    return out


def merge_lat_why(lat_whys):
    """Add up many PowerRecord.lat_why (list<LatWhyEntry>; None skipped): {(kind, why): count}. An entry with a kind or class the contract does not have, or a bad count, is skipped as a whole
    (a node and a Hub of different contract versions must not break health)."""
    c = contract.base()
    kinds, whys = c["enums"]["LatKind"], c["enums"]["LatWhy"]
    out = {}
    for lw in lat_whys:
        for e in lw if isinstance(lw, list) else ():
            try:
                kind, why, count = e["kind"], e["why"], int(e["count"])
            except (KeyError, TypeError, ValueError):
                continue
            if kind not in kinds or why not in whys or count < 0:
                continue
            out[(kind, why)] = out.get((kind, why), 0) + count
    return out


def summarize_lat_why(lat_whys):
    """One row per kind of interaction that had a refresh: [{"kind", "total", "partial", "debt", "piggyback", "page"}], kinds and classes in the contract's order; None when nothing was reported.
    "debt" is the flash in the middle of use (a small update that met a tile with too much afterimage), the number to keep low."""
    c = contract.base()
    merged = merge_lat_why(lat_whys)
    rows = []
    for kind in c["enums"]["LatKind"]:
        counts = {why: merged.get((kind, why), 0) for why in c["enums"]["LatWhy"]}
        if sum(counts.values()) > 0:
            rows.append(dict({"kind": kind, "total": sum(counts.values())}, **counts))
    return rows or None


def summarize_lat(lats):
    """合併之後每個種類一列：[{"kind", "count", "phases": {階段: {"p50", "p90", "max"}}}]，種類與階段照契約的順序；沒有任何樣本回 None。
    count 是這個種類的互動次數（三個階段的次數一樣；對不上時取最大的）。"""
    c = contract.base()
    merged = merge_lat(lats)
    bounds = lat_bounds()
    rows = []
    for kind in c["enums"]["LatKind"]:
        phases = {}
        for phase in c["enums"]["LatPhase"]:
            m = merged.get((kind, phase))
            if m is not None and sum(m["hist"]) > 0:
                phases[phase] = {"count": sum(m["hist"]), "p50": lat_percentile(m["hist"], m["max"], 50, bounds),
                                 "p90": lat_percentile(m["hist"], m["max"], 90, bounds), "max": m["max"]}
        if phases:
            rows.append({"kind": kind, "count": max(p["count"] for p in phases.values()),
                         "phases": {k: {x: v[x] for x in ("p50", "p90", "max")} for k, v in phases.items()}})
    return rows or None


def summarize_fail_log(logs):
    """Why the rounds that did not connect did not (woke.fail_log, contract FailEntry: code and ms; every check-in carries only what happened since the one before it, so lists can be added).
    `logs` is an iterable of such lists (a missing or malformed one is skipped). Returns [{"code", "count", "avg_ms"}], most frequent first (ties in the contract's FailCode order), or None when
    nothing was reported. A code the contract does not know is counted as "other": an older Hub reading a newer device never fails on a name."""
    c = contract.base()
    known = list(c["enums"]["FailCode"])
    count, total = {}, {}
    for log in logs:
        for e in log if isinstance(log, list) else ():
            if not isinstance(e, dict):
                continue
            code = e.get("code") if e.get("code") in known else "other"
            ms = e.get("ms") if isinstance(e.get("ms"), int) and not isinstance(e.get("ms"), bool) and e["ms"] >= 0 else 0
            count[code] = count.get(code, 0) + 1
            total[code] = total.get(code, 0) + ms
    rows = [{"code": k, "count": count[k], "avg_ms": total[k] // count[k]} for k in known if k in count]
    rows.sort(key=lambda r: -r["count"])
    return rows or None
