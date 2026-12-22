"""韌體 OTA 的 Hub 端（B）：公告最新版、節點醒來時比對、經 BorrowLink session 分塊推送、回報進度。

公告放在 <state-dir>/firmware/latest-<板子 id>.json（由 `weave device ota publish` 寫入，一種板子一份；映像本體也在同目錄）。
節點只會收到「自己那種板子」的公告：宣告裡的 board 要和公告的 board 一樣。沒有 board 欄位的舊版 latest.json 一律不推（不知道它是哪種板子的映像，
推錯板子比不更新糟）。
節點每次完成宣告（node_up）就檢查一次：它宣告了 sys.firmware 且方法齊全、版本和公告不同 → 在同一個
醒著的連線裡 begin → chunk×N → finish；節點驗 sha256 後自己切槽重開機。進度寫
ota-status-<節點名>.json（state／received／total／from／to），trace 也留事件。
失敗只記下來，不重試同一次醒來（下一次醒來會再比對）；節點端失敗一律留舊版。
裝置的更新畫面（設定 › 更新、更新中、完成）的主機這一半也在這裡（kind hub.firmware：offer、update）：「有沒有新版」「使用者按了現在更新沒有」「取消過沒」只有這裡記一份；
進度是裝置自己的（node_core 讀自己寫到哪），ota-status 檔是這裡推送的紀錄，給 `weave device ota status` 看。
被退回：推過版本 X 的節點之後回來跑的不是 X（開機失敗，bootloader 退回舊版；status 的 rejected 是 true），Hub 在下一次比對時把「X 被這個節點退回」記成 rejected（from＝它回來跑的版本、to＝X），之後自動推送跳過 X；
公告換成別的版本才重新評估，使用者在裝置上按「現在更新」（hub.firmware.update）仍可手動再試。
rejected 的記錄帶 pushed_at（推完、等重開機的時間）與 crash_keys：那段時間（pushed_at 到記錄之後 LINK_GRACE_S 秒）該節點在 nodes/<節點>/resets.jsonl 存好的異常重開機紀錄的 key（只放引用，內容與解碼結果只在 resets.jsonl 一份；
當機的是現在跑的版本、不是退回前那一版的紀錄 crash_same_image＝True 不算）。節點退回後回來、Hub 發現被退回與 nodehealth 存好當機紀錄兩件事誰先誰後不一定：記 rejected 時先連已經有的，之後 nodehealth 存好的（hub.crash_hooks）再補連。
crash_keys 是空的＝沒有當機紀錄（連不上主機、看門狗或斷電都不會留）。trial_keys 同樣是引用：被退回的那個版本試開機時裝置另外存的 log（hub/triallog.py 存的 nodes/<節點>/trials/<key>.log）的 key，
沒有 panic 的失敗靠它說原因；證據更早或更晚存好都一樣（記 rejected 時先連已經有的，之後存好的經 hub.trial_hooks 補連）。白話結論由 `weave device ota status` 與 `weave device health` 說（cli/health.py 擁有措辭）。取消、退回都是這一條規則（_blocked）：進度檔的 state 是 cancelled 或 rejected 且 to 就是公告的版本。
演練公告（drill）同一條規則，只多一點：演練的映像本來就是壞的，結果（拒收、失敗、退回）就是要驗的東西，所以 failed 也算；不重試。
取消是裝置自己的事（sys.update.cancel：下載時裝置上的 app 對主機的呼叫不會送出，node_core 收韌體時不送它們）：Hub 從下一塊 chunk 的 `ota_cancelled` 回覆聽到，記成 cancelled，之後不再自動推這個版本。裝置的系統設定「更新方式」是「先問我」時，
裝置對沒帶 confirmed 的 begin 回 ota_deferred、defer＝ask（Hub 從來不讀那個設定，只聽裝置怎麼答）：狀態記成 waiting_user，不推，等使用者按「現在更新」（hub.firmware.update）。
公告是 CLI 寫檔（`weave device ota publish` 在另一個行程，打不到 Hub），所以 Hub 每 POLL_S 秒看一次公告檔有沒有變：變了就對「現在已連線、
板子相符」的節點跑同一個 maybe_update（同樣的 busy、方法齊全、版號規則、sha256 檢查）。一直醒著連著的節點（使用者正在用）不會再有 node_up，
沒有這一步它永遠收不到新公告。只有公告「變了」才再推，所以失敗的節點不會每 POLL_S 秒重試、已經是新版的節點只多一次 status 查詢。
"""
import asyncio
import datetime
import hashlib
import json
import time
from pathlib import Path

from contract import cbor
from hub import ids, perms, nodehealth, triallog
from hub.hub import Endpoint
from hub.molt_release import should_update
from link import message as M

CHUNK_MAX = 8192
CHUNK_MIN = 1024
FRAMES_PER_CHUNK = 8
RPC_TIMEOUT = 60.0          # 不小於 hub.KIND_RPC_TIMEOUT["sys.firmware"]：Hub 那邊先逾時，這邊才讀得到原因
MAX_RETRIES = 3
POLL_S = 5.0                # 看公告檔有沒有變的間隔（秒）：stat＋讀幾個小 json，成本可以忽略
CANCELLED_REPLY = "ota_cancelled"   # chunk 的回覆以它開頭：使用者在裝置上取消了
DEFER_ASK = "ask"           # begin 結果的 defer 欄位：裝置的更新方式是「先問我」，使用者還沒按
DEFERRED = "ota_deferred"   # 節點的 begin 回覆以它開頭：節點現在不收（電量太低，要高於 30% 或插電），不是失敗，晚點再推
WAIT_USER = "waiting_user"  # 狀態：裝置的更新方式是「先問我」，等使用者在裝置上按「現在更新」
CANCELLED = "cancelled"     # 狀態：使用者取消過這個版本：不再自動推，等他再按「現在更新」
REJECTED = "rejected"       # 狀態：推過這個版本，節點回來跑的不是它（開機失敗被退回）：不再自動推，等他再按「現在更新」
LINK_GRACE_S = 600.0        # 被退回的記錄：推完之後到「記成 rejected」之後這麼久內存好的異常重開機紀錄，算這次失敗的證據（Hub 晚一點才發現被退回、或當機紀錄晚一點才存好都算）
START_WAIT_S = 30.0         # hub.firmware.update 最多等裝置收下（begin 通過）這麼久
DEFER_RETRY_S = 900.0       # 節點一直連著（同步頻率「即時」）就不會有 node_up：被延後的節點隔這麼久再比對一次（節點每個同步窗口重連時本來就會再比對）


class _Caller(Endpoint):
    """Hub 內部端點：代 FirmwareManager 對節點發 RPC，走和 app 一樣的 Hub 檢查點（同 hub/deploy.py 的做法）。"""
    kind = "app"
    role = perms.HUB

    def __init__(self, hub, name="hub-firmware"):
        super().__init__(ids.node_id_for(name), name)
        self.hub = hub
        self.futs = {}
        self._seq = 0

    def send_deliver(self, did, source_id, topic, payload):
        self.hub.ack(self, did)
        if topic != self.hub.T["rpc_reply"]:
            return
        try:
            rep = cbor.loads(payload)
        except cbor.CborError:
            return
        f = self.futs.pop(rep.get("id"), None)
        if f is not None and not f.done():
            f.set_result(rep)

    async def call(self, node_id, cap, method, args=None, timeout=RPC_TIMEOUT):
        self._seq += 1
        rid = self._seq
        fut = asyncio.get_running_loop().create_future()
        self.futs[rid] = fut
        req = {"id": rid, "to": node_id, "cap": cap, "method": method, "args": args or {}}
        st = self.hub.publish(self, self.hub.T["rpc_request"], cbor.dumps(req))
        if st != M.ACK_ACCEPTED:
            self.futs.pop(rid, None)
            raise RuntimeError("Hub 拒絕了請求（%s）" % M.ACK_NAMES[st])
        try:
            rep = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.futs.pop(rid, None)
            raise RuntimeError("節點在 %.0f 秒內沒有回覆" % timeout) from None
        if not rep.get("ok"):
            raise RuntimeError(str(rep.get("error", "unknown")))
        return rep.get("result") or {}


def chunk_for(peer_max_rx, frames=FRAMES_PER_CHUNK):
    """依對方的 frame 上限決定一塊多大（見模組說明）。不知道對方的上限就用最小的。"""
    if not isinstance(peer_max_rx, int) or peer_max_rx <= 16:
        return CHUNK_MIN
    n = frames * (peer_max_rx - 16)
    return max(CHUNK_MIN, min(CHUNK_MAX, n // 256 * 256))


def latest_name(board):
    return "latest-%s.json" % board


def _is_timeout(e):
    """Hub 的 RPC 逾時（"timeout: …"）或 _Caller 自己等不到（"…沒有回覆"）。"""
    m = str(e)
    return m.startswith("timeout") or "沒有回覆" in m


def read_latest(firmware_dir, board):
    """這種板子的公告檔（latest-<board>.json）。沒有、壞掉、或裡面的 board 對不上都回傳 None（不推送）。"""
    p = Path(firmware_dir) / latest_name(board)
    try:
        d = json.loads(p.read_text())
        img = Path(firmware_dir) / d["file"]
        if d.get("board") == board and img.exists() and img.stat().st_size == d["size"]:
            return d
    except (OSError, ValueError, KeyError):
        pass
    return None


def announcements(firmware_dir):
    """目前有效的公告：{板子 id: 簽章}。簽章變了＝公告換了（新版本、同版本重新公告、演練旗標）。壞掉或寫到一半的檔案（read_latest 回 None）不算。"""
    out = {}
    for p in Path(firmware_dir).glob("latest-*.json"):
        board = p.name[len("latest-"):-len(".json")]
        d = read_latest(firmware_dir, board)
        if d is not None:
            out[board] = (d["version"], d["sha256"], d.get("drill") is True, d.get("published_at"))
    return out


def has_unscoped_latest(firmware_dir):
    """舊版 latest.json（沒有 board 欄位）還在：提醒操作的人重新公告，但絕不推。"""
    try:
        d = json.loads((Path(firmware_dir) / "latest.json").read_text())
        return isinstance(d, dict) and not d.get("board")
    except (OSError, ValueError):
        return False


def _read_image(path):
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


class OtaDeferred(RuntimeError):
    """節點說「現在不要」（begin 的回覆以 ota_deferred 開頭）：不是失敗，不中止、不記錯誤，晚點再來。ask＝它在等使用者按「現在更新」（回覆的 defer 欄位）。"""

    def __init__(self, msg, ask=False):
        super().__init__(msg)
        self.ask = ask


class OtaCancelled(RuntimeError):
    """使用者在裝置上取消了：裝置對下一塊 chunk 回 `ota_cancelled:`（取消是裝置自己的事，sys.update.cancel；下載時裝置上的 app 對主機的呼叫送不出來）。不是失敗。"""


def _epoch(stamp, fallback):
    """公告的 published_at（"2026-11-26T09:12:00+0800"）轉成 Unix 秒；讀不懂就用 fallback。"""
    try:
        return int(datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except (TypeError, ValueError):
        return fallback


class FirmwareManager:
    kind = "hub.firmware"
    bindable = True                                 # 主機借給裝置上的 app（設定的更新頁、更新中的畫面 need 它）：hub/devbind.py 照一般能力綁定

    def __init__(self, hub, firmware_dir, chunk=None, rpc_timeout=RPC_TIMEOUT, max_retries=MAX_RETRIES, poll_s=POLL_S, clock=None, state_dir=None):
        """chunk：固定的一塊大小（None＝依連線決定，見 chunk_for）。rpc_timeout：每個 begin／chunk／finish 等多久。
        poll_s：看公告檔有沒有變的間隔（秒）；0＝不盯（只在節點連上時比對）。在事件迴圈裡建立時才會開始盯。
        clock：現在的 Unix 秒（預設 time.time）；「最近一次比對」與進度檔的時間用它，測試給固定的時間。
        state_dir：狀態目錄（nodes/<節點>/resets.jsonl 在裡面），預設是公告資料夾的上一層。"""
        self.clock = clock or time.time
        self.chunk = chunk
        self.rpc_timeout = rpc_timeout
        self.max_retries = max_retries
        self.hub = hub
        self.dir = Path(firmware_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_dir = Path(state_dir) if state_dir else self.dir.parent
        self.caller = _Caller(hub)
        self.busy = set()
        self._retry_at = {}                             # node_id → 時間（time.monotonic）：被延後的節點什麼時候再推
        self._confirmed = {}                            # node_id → 版本：使用者在裝置上按了「現在更新」的那個版本（到推成、失敗、取消為止）
        self._started = {}                              # node_id → Future：hub.firmware.update 在等裝置收下（begin 的結果）
        self._stored = None                             # the ticket of the status that was written last
        self._checked = {}                              # 節點名稱 → 最近一次比對版本的時間（time.time）
        hub.register_app(self.caller)
        hub.node_up_hooks.append(self._on_node_up)
        hub.crash_hooks.append(self._link_crashes)
        hub.trial_hooks.append(self._link_trials)
        self._announced = announcements(self.dir)       # 啟動時已經有的公告當基準：連著的節點本來就各自比對過了，只有「之後變的」才算新公告
        self._watch = None
        if poll_s:
            try:
                self._watch = asyncio.get_running_loop().create_task(self._watch_loop(poll_s))
            except RuntimeError:
                pass                                    # 不在事件迴圈裡（單元測試直接建）：不盯
            else:
                hub._tasks.add(self._watch)             # Hub.stop 會一併取消
                self._watch.add_done_callback(hub._tasks.discard)

    async def _watch_loop(self, poll_s):
        while True:
            await asyncio.sleep(poll_s)
            try:
                self.check_announcements()
                self.check_deferred()
            except Exception as e:  # noqa: BLE001 盯公告壞掉不能讓它停下來，也不能拖垮 Hub
                self.hub.trace.emit("ota_watch_error", error=str(e)[:200])

    def check_announcements(self):
        """公告變了的板子 → 對已連線、板子相符的節點排一次 maybe_update。回傳被排到的節點名稱（測試用）。"""
        now = announcements(self.dir)
        offered = []
        for board, sig in now.items():
            if self._announced.get(board) == sig:
                continue
            self._announced[board] = sig
            for rec in list(self.hub.registry.values()):
                if rec.ep is None or getattr(rec, "kind", "node") != "node" or rec.board != board:
                    continue
                offered.append(rec.name)
                asyncio.ensure_future(self.maybe_update(rec.node_id, rec.name))
        return offered

    def check_deferred(self):
        """被延後的節點（電量不夠）：時間到了、還連著就再比對一次。回傳被排到的節點名稱（測試用）。"""
        now = time.monotonic()
        offered = []
        for node_id, at in list(self._retry_at.items()):
            if at > now:
                continue
            del self._retry_at[node_id]
            rec = self.hub.registry.get(node_id)
            if rec is None or rec.ep is None:
                continue                                # 離線了：下次連上（node_up）自然會比對
            offered.append(rec.name)
            asyncio.ensure_future(self.maybe_update(node_id, rec.name))
        return offered

    @staticmethod
    def _blocked(prev, latest):
        """進度檔記著「這個公告版本不要再自動推給這個節點」：使用者取消過、或推過被退回。演練版本連 failed 也算（見模組說明）。"""
        if prev.get("to") != latest["version"]:
            return False
        return prev.get("state") in (CANCELLED, REJECTED) or (latest.get("drill") is True and prev.get("state") == "failed")

    def _note_rejection(self, name, board, cur, rejected_flag):
        """上一次推送停在 rebooting（finish 通過、等重開機換版），節點回來跑的卻不是那個版本：記成被退回（回傳被退回的版本）；其他情況回傳 None。"""
        prev = self._status_of(name)
        if prev.get("state") != "rebooting" or not prev.get("to") or cur == prev["to"]:
            return None
        pushed = prev.get("at")
        keys = self._crash_keys(name, pushed, self.clock() + LINK_GRACE_S) if isinstance(pushed, (int, float)) else []
        trials = triallog.for_version(self.state_dir, name, prev["to"], since=pushed) if isinstance(pushed, (int, float)) else []
        self._status(name, board=board, state=REJECTED, version=cur, device_rejected=rejected_flag is True, pushed_at=pushed, crash_keys=keys, trial_keys=trials,
                     **{"from": cur, "to": prev["to"]})
        return prev["to"]

    def _crash_keys(self, name, since, until):
        """這個節點在 [since, until] 存好的異常重開機紀錄的 key（由舊到新）。當機的是現在跑的版本（crash_same_image 為 True）不是這次新版失敗的證據，不算。"""
        return [r["key"] for r in nodehealth.read_resets(self.state_dir, name)
                if r.get("key") and r.get("reset") in nodehealth.ABNORMAL and isinstance(r.get("at"), (int, float)) and since <= r["at"] <= until
                and r.get("crash_same_image") is not True]

    def _link_crashes(self, name, entry=None):
        """nodehealth 存好一筆紀錄時：這個節點若記著 rejected、而且那筆落在它的時間窗裡，把 key 補進 crash_keys（只放引用）。"""
        st = self._status_of(name)
        if st.get("state") != REJECTED or not isinstance(st.get("pushed_at"), (int, float)) or not isinstance(st.get("at"), (int, float)):
            return
        keys = self._crash_keys(name, st["pushed_at"], st["at"] + LINK_GRACE_S)
        if keys != st.get("crash_keys"):
            st["crash_keys"] = keys
            self._write_status(name, st)                # at 不變：它是「記成 rejected」的時間，時間窗以它為準
            self.hub.trace.emit("ota_status", node=name, state=REJECTED, crash_keys=keys)

    def _link_trials(self, name, entry=None):
        """hub/triallog.py 存好一次試開機的 log 時：這個節點若記著 rejected、而且那份 log 是被退回的那個版本、在推送之後存的，把 key 補進 trial_keys（只放引用，內容在 trials/<key>.log 一份）。"""
        st = self._status_of(name)
        if st.get("state") != REJECTED or not isinstance(st.get("pushed_at"), (int, float)):
            return
        keys = triallog.for_version(self.state_dir, name, st.get("to"), since=st["pushed_at"])
        if keys != st.get("trial_keys"):
            st["trial_keys"] = keys
            self._write_status(name, st)                # at 不變
            self.hub.trace.emit("ota_status", node=name, state=REJECTED, trial_keys=keys)

    def _write_status(self, name, d):
        self._stored = self.hub.storage.put(self.dir / ("ota-status-%s.json" % name), json.dumps(d, ensure_ascii=False, indent=1), keep=True)

    def _status(self, name, **kw):
        d = {"node": name, "at": self.clock()}
        d.update(kw)
        self._write_status(name, d)
        self.hub.trace.emit("ota_status", node=name, **{k: v for k, v in kw.items() if k != "image"})

    def _on_node_up(self, ep, manifest):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        asyncio.ensure_future(self.maybe_update(ep.node_id, ep.name))

    def _signal(self, node_id, what):
        """hub.firmware.update 在等裝置收下：第一個說得出結果的地方叫醒它（begin 通過、被擋、沒有新版…）。"""
        fut = self._started.pop(node_id, None)
        if fut is not None and not fut.done():
            fut.set_result(what)

    def _status_of(self, name):
        try:
            return json.loads(self.hub.storage.read_text(self.dir / ("ota-status-%s.json" % name)))
        except (OSError, ValueError):
            return {}

    async def maybe_update(self, node_id, name):
        try:
            await self._maybe_update(node_id, name)
        finally:
            self._signal(node_id, "ended")
        if self._stored is not None:
            await asyncio.gather(self._stored, return_exceptions=True)      # finished means: what came of it is in the file (a failure to store it was reported)

    async def _maybe_update(self, node_id, name):
        if node_id in self.busy:
            self._signal(node_id, "busy")
            return
        rec = self.hub.registry.get(node_id)
        if rec is None or rec.ep is None:
            self._signal(node_id, "offline")
            return
        decl = next((d for d in rec.caps if d["kind"] == "sys.firmware"), None)
        if decl is None or not {"status", "begin", "chunk", "finish"} <= set(decl["methods"]):
            return                      # 沒有完整 OTA 方法（例如模擬節點只有 status）：不推
        self._checked[name] = self.clock()
        latest = read_latest(self.dir, rec.board)
        if latest is None:
            if has_unscoped_latest(self.dir):
                self._status(name, board=rec.board, state="skipped", error="latest.json 沒有 board 欄位，不知道是哪種板子的映像，沒有推送；"
                             "用 `weave device ota publish --board …` 重新公告")
            self._signal(node_id, "no_offer")
            return
        confirmed = self._confirmed.get(node_id) == latest["version"]
        if self._blocked(self._status_of(name), latest) and not confirmed:
            return                      # 取消過、或推過被退回：不再自動推，等使用者在裝置上再按「現在更新」
        self.busy.add(node_id)
        cap = decl["id"]
        cur = None
        try:
            st = await self.caller.call(node_id, cap, "status", {})
            cur = st.get("version", "")
            if self._note_rejection(name, rec.board, cur, st.get("rejected")) == latest["version"] and not confirmed:
                return                  # 剛發現公告的這一版被退回：記下來，這一次就不再推（公告若已經換成別的版本，往下照常評估）
            drill = latest.get("drill") is True
            # 演練公告（weave device ota publish --drill，版號 drill-…，解析不出來所以版號規則推不了）：和裝置跑的版號不同就推；
            # 版號判斷走轉換層 lib（和 Molt 同規則）：release 明確比較新才推。相等、裝置比較新、或任一邊無法解析（例如開發版 git-sha）都不推。
            if cur == latest["version"] or not (drill or should_update(cur, latest["version"])):
                self._status(name, board=rec.board, state="up_to_date", version=cur)
                self._signal(node_id, "up_to_date")
                return
            data, digest = await asyncio.to_thread(_read_image, self.dir / latest["file"])
            if digest != latest["sha256"]:
                self._status(name, board=rec.board, state="failed", error="公告映像的 sha256 與 latest.json 不符，沒有推送",
                             **{"from": cur, "to": latest["version"]})
                self._signal(node_id, "failed")
                return
            self._status(name, board=rec.board, state="downloading", received=0, total=len(data),
                         **{"from": cur, "to": latest["version"]})
            t = self.rpc_timeout
            args = {"version": latest["version"], "size": len(data), "sha256": latest["sha256"]}
            if confirmed:
                args["confirmed"] = True            # 使用者已經在裝置上按了「現在更新」：更新方式是「先問我」的裝置才肯收
            r = await self.caller.call(node_id, cap, "begin", args, timeout=t)
            if not r.get("ok"):
                err = r.get("error") or "begin 被拒絕"
                if err.startswith(DEFERRED):
                    raise OtaDeferred(err, ask=r.get("defer") == DEFER_ASK)
                raise RuntimeError(err)
            self._signal(node_id, "started")
            chunk = self.chunk or chunk_for(getattr(getattr(rec.ep, "session", None), "peer_max_rx", None))
            off, retries, last_status = 0, 0, -1
            while off < len(data):
                part = data[off:off + chunk]
                try:
                    r = await self.caller.call(node_id, cap, "chunk", {"offset": off, "data": part}, timeout=t)
                except RuntimeError as e:
                    if not _is_timeout(e) or retries >= self.max_retries:
                        raise
                    retries += 1            # 回覆可能掉了：同一塊再送，節點若已經收過會用 received 告訴我們它在哪
                    continue
                if not r.get("ok"):
                    if str(r.get("error", "")).startswith(CANCELLED_REPLY):
                        raise OtaCancelled()
                    got = r.get("received")
                    if isinstance(got, int) and 0 <= got <= len(data) and got != off and retries < self.max_retries:
                        retries += 1
                        off = got           # 節點說它真正收到哪：從那裡接
                        continue
                    raise RuntimeError(r.get("error") or "chunk 被拒絕")
                off += len(part)
                if off - last_status >= chunk * 16 or off == len(data):
                    last_status = off
                    self._status(name, board=rec.board, state="downloading", received=off, total=len(data),
                                 **{"from": cur, "to": latest["version"]})
            r = await self.caller.call(node_id, cap, "finish", {}, timeout=t)
            if not r.get("ok"):
                raise RuntimeError(r.get("error") or "finish 被拒絕")
            self._confirmed.pop(node_id, None)
            self._status(name, board=rec.board, state="rebooting", received=off, total=len(data),
                         **{"from": cur, "to": latest["version"]})
        except OtaDeferred as e:
            # 節點現在不收：什麼都還沒開始，不用 abort；晚點再來（節點下次連上時、或隔 DEFER_RETRY_S 還連著）。
            # 電量不夠記成「等電量」；更新方式是「先問我」記成「等使用者」（裝置已經發了通知，使用者按「現在更新」會帶 confirmed 再推一次）。
            self._status(name, board=rec.board, state=WAIT_USER if e.ask else "waiting_battery", error=str(e)[:200],
                         **{"from": cur, "to": latest["version"]})
            self._retry_at[node_id] = time.monotonic() + DEFER_RETRY_S
            self._signal(node_id, "deferred")
        except OtaCancelled:
            self._confirmed.pop(node_id, None)
            self._status(name, board=rec.board, state=CANCELLED, **{"from": cur, "to": latest["version"]})
            self._signal(node_id, "cancelled")
        except Exception as e:  # noqa: BLE001 節點離線、回絕都只記進度；下次醒來再比對
            self._confirmed.pop(node_id, None)
            self._status(name, board=rec.board, state="failed", error=str(e)[:200],
                         **{"from": cur, "to": latest["version"]})
            try:
                await self.caller.call(node_id, cap, "abort", {}, timeout=5.0)
            except Exception:  # noqa: BLE001
                pass
            self._signal(node_id, "failed")
        finally:
            self.busy.discard(node_id)

    # ------------------------------------------------------------------ hub.firmware：裝置的更新畫面問的（offer、update）

    def _rec_online(self, name):
        nid = ids.node_id_for(name)
        rec = self.hub.registry.get(nid)
        if rec is None or rec.ep is None or not rec.ep.online or getattr(rec, "kind", "node") != "node":
            return nid, None
        return nid, rec

    @staticmethod
    def _answer(ok, code, message, **more):
        out = {"ok": ok, "message": message, "reasons": []}
        if code:
            out["code"] = code
        out.update(more)
        return out

    def _offer_state(self, node_id, name, latest):
        """主機對這台的更新做到哪（hub.firmware.offer 的 state）：進度檔是推送的紀錄，只有「這個公告版本」的結論才算數。"""
        if node_id in self.busy:
            return "downloading"
        st = self._status_of(name)
        if st.get("to") == latest["version"] and st.get("state") in (WAIT_USER, "waiting_battery", CANCELLED, REJECTED, "failed"):
            return st["state"]
        return "idle"

    async def m_offer(self, a):
        name = a["node"]
        nid, rec = self._rec_online(name)
        if rec is None:
            return self._answer(False, "offline", "the device is not connected")
        out = self._answer(True, None, "ok", available=False)
        if name in self._checked:
            out["checked"] = int(self._checked[name])
        latest = read_latest(self.dir, rec.board)
        decl = next((d for d in rec.caps if d["kind"] == "sys.firmware"), None)
        if latest is None or decl is None:
            return out
        try:
            cur = (await self.caller.call(nid, decl["id"], "status", {}, timeout=10.0)).get("version", "")
        except Exception:  # noqa: BLE001 裝置這一刻不回：用最近一次比對時記下的版本
            cur = self._status_of(name).get("from") or ""
        if cur:
            out["from"] = cur
        drill = latest.get("drill") is True
        if cur and ((drill and cur != latest["version"]) or (not drill and should_update(cur, latest["version"]))):
            try:
                made = (self.dir / latest["file"]).stat().st_mtime
            except OSError:
                made = time.time()
            out.update(available=True, to=latest["version"], size=int(latest["size"]), at=_epoch(latest.get("published_at"), int(made)),
                       state=self._offer_state(nid, name, latest))
        return out

    async def m_update(self, a):
        name = a["node"]
        nid, rec = self._rec_online(name)
        if rec is None:
            return self._answer(False, "offline", "the device is not connected")
        latest = read_latest(self.dir, rec.board)
        if latest is None:
            return self._answer(False, "no_offer", "no firmware is announced for this board")
        if nid in self.busy:
            return self._answer(False, "busy", "an update is already running on this device")
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._confirmed[nid] = latest["version"]        # 使用者說好了：這一次 begin 帶 confirmed；推成、失敗、取消為止都算
        self._started[nid] = fut
        self._retry_at.pop(nid, None)
        task = asyncio.ensure_future(self.maybe_update(nid, rec.name))
        self.hub._tasks.add(task)
        task.add_done_callback(self.hub._tasks.discard)
        try:
            what = await asyncio.wait_for(fut, START_WAIT_S)
        except asyncio.TimeoutError:
            what = "timeout"
        if what == "started":
            return self._answer(True, None, "the update has started")
        table = {"deferred": ("deferred", "the device cannot take an update now (battery)"),
                 "up_to_date": ("up_to_date", "the device already runs the announced version"),
                 "no_offer": ("no_offer", "no firmware is announced for this board"),
                 "offline": ("offline", "the device is not connected"),
                 "busy": ("busy", "an update is already running on this device")}
        code, msg = table.get(what, ("failed", "the update did not start"))
        if what not in table:
            self._confirmed.pop(nid, None)
        return self._answer(False, code, msg)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = h.c["capabilities"]["hub.firmware"]["methods"].get(req["method"])
        err, args = None, {}
        if mdef is None:
            err = "no_such_method: hub.firmware has no method %s" % req["method"]
        else:
            try:
                args = h.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:
            read = req["method"] == "offer"
            err = h.permission_error(ep, "control", "hub.firmware", req["method"], app=req.get("app"), quiet=read)
        if err is not None:
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        task = asyncio.ensure_future(self._run(ep, req, args))
        h._tasks.add(task)
        task.add_done_callback(h._tasks.discard)
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            result = json.loads(json.dumps(await getattr(self, "m_" + req["method"])(args), ensure_ascii=False, default=str))
            h._send_reply(ep.node_id, req["id"], h.hub_id, True, result=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error="internal: %s: %s" % (type(e).__name__, e))
