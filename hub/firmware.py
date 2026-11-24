"""韌體 OTA 的 Hub 端（B）：公告最新版、節點醒來時比對、經 BorrowLink session 分塊推送、回報進度。

公告放在 <state-dir>/firmware/latest-<板子 id>.json（由 `weave device ota publish` 寫入，一種板子一份；映像本體也在同目錄）。
節點只會收到「自己那種板子」的公告：宣告裡的 board 要和公告的 board 一樣。沒有 board 欄位的舊版 latest.json 一律不推（不知道它是哪種板子的映像，
推錯板子比不更新糟）。
節點每次完成宣告（node_up）就檢查一次：它宣告了 sys.firmware 且方法齊全、版本和公告不同 → 在同一個
醒著的連線裡 begin → chunk×N → finish；節點驗 sha256 後自己切槽重開機。進度寫
ota-status-<節點名>.json（state／received／total／from／to），trace 也留事件。
失敗只記下來，不重試同一次醒來（下一次醒來會再比對）；節點端失敗一律留舊版。
公告是 CLI 寫檔（`weave device ota publish` 在另一個行程，打不到 Hub），所以 Hub 每 POLL_S 秒看一次公告檔有沒有變：變了就對「現在已連線、
板子相符」的節點跑同一個 maybe_update（同樣的 busy、方法齊全、版號規則、sha256 檢查）。一直醒著連著的節點（使用者正在用）不會再有 node_up，
沒有這一步它永遠收不到新公告。只有公告「變了」才再推，所以失敗的節點不會每 POLL_S 秒重試、已經是新版的節點只多一次 status 查詢。
"""
import asyncio
import hashlib
import json
import time
from pathlib import Path

import contract
from contract import cbor
from hub import ids
from hub.hub import Endpoint
from hub.molt_release import should_update
from link import message as M

CHUNK_MAX = 8192
CHUNK_MIN = 1024
FRAMES_PER_CHUNK = 8
RPC_TIMEOUT = 60.0          # 不小於 hub.KIND_RPC_TIMEOUT["sys.firmware"]：Hub 那邊先逾時，這邊才讀得到原因
MAX_RETRIES = 3
POLL_S = 5.0                # 看公告檔有沒有變的間隔（秒）：stat＋讀幾個小 json，成本可以忽略
DEFERRED = "ota_deferred"   # 節點的 begin 回覆以它開頭：節點現在不收（電量太低，要高於 30% 或插電），不是失敗，晚點再推
DEFER_RETRY_S = 900.0       # 節點一直連著（同步頻率「即時」）就不會有 node_up：被延後的節點隔這麼久再比對一次（節點每個同步窗口重連時本來就會再比對）


class _Caller(Endpoint):
    """Hub 內部端點：代 FirmwareManager 對節點發 RPC，走和 app 一樣的 Hub 檢查點（同 hub/deploy.py 的做法）。"""
    kind = "app"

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


class OtaDeferred(RuntimeError):
    """節點說「現在不要」（begin 的回覆以 ota_deferred 開頭）：不是失敗，不中止、不記錯誤，晚點再來。"""


class FirmwareManager:
    def __init__(self, hub, firmware_dir, chunk=None, rpc_timeout=RPC_TIMEOUT, max_retries=MAX_RETRIES, poll_s=POLL_S):
        """chunk：固定的一塊大小（None＝依連線決定，見 chunk_for）。rpc_timeout：每個 begin／chunk／finish 等多久。
        poll_s：看公告檔有沒有變的間隔（秒）；0＝不盯（只在節點連上時比對）。在事件迴圈裡建立時才會開始盯。"""
        self.chunk = chunk
        self.rpc_timeout = rpc_timeout
        self.max_retries = max_retries
        self.hub = hub
        self.dir = Path(firmware_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.caller = _Caller(hub)
        self.busy = set()
        self._retry_at = {}                             # node_id → 時間（time.monotonic）：被延後的節點什麼時候再推
        hub.register_app(self.caller)
        hub.node_up_hooks.append(self._on_node_up)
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

    def _drill_file(self, name):
        return self.dir / ("ota-drill-%s.json" % name)

    def _drill_attempted(self, name, version):
        try:
            return version in json.loads(self._drill_file(name).read_text()).get("versions", [])
        except (OSError, ValueError, AttributeError):
            return False

    def _drill_unmark(self, name, version):
        try:
            seen = json.loads(self._drill_file(name).read_text()).get("versions", [])
            self._drill_file(name).write_text(json.dumps({"versions": [v for v in seen if v != version]}))
        except (OSError, ValueError, AttributeError):
            pass

    def _drill_mark(self, name, version):
        try:
            seen = json.loads(self._drill_file(name).read_text()).get("versions", [])
        except (OSError, ValueError, AttributeError):
            seen = []
        try:
            self._drill_file(name).write_text(json.dumps({"versions": (seen + [version])[-50:]}))
        except OSError:
            pass

    def _status(self, name, **kw):
        d = {"node": name, "at": time.time()}
        d.update(kw)
        try:
            (self.dir / ("ota-status-%s.json" % name)).write_text(json.dumps(d, ensure_ascii=False, indent=1))
        except OSError:
            pass
        self.hub.trace.emit("ota_status", node=name, **{k: v for k, v in kw.items() if k != "image"})

    def _on_node_up(self, ep, manifest):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        asyncio.ensure_future(self.maybe_update(ep.node_id, ep.name))

    async def maybe_update(self, node_id, name):
        if node_id in self.busy:
            return
        rec = self.hub.registry.get(node_id)
        if rec is None or rec.ep is None:
            return
        decl = next((d for d in rec.caps if d["kind"] == "sys.firmware"), None)
        if decl is None or not {"status", "begin", "chunk", "finish"} <= set(decl["methods"]):
            return                      # 沒有完整 OTA 方法（例如模擬節點只有 status）：不推
        latest = read_latest(self.dir, rec.board)
        if latest is None:
            if has_unscoped_latest(self.dir):
                self._status(name, board=rec.board, state="skipped", error="latest.json 沒有 board 欄位，不知道是哪種板子的映像，沒有推送；"
                             "用 `weave device ota publish --board …` 重新公告")
            return
        self.busy.add(node_id)
        cap = decl["id"]
        cur = None
        try:
            st = await self.caller.call(node_id, cap, "status", {})
            cur = st.get("version", "")
            drill = latest.get("drill") is True
            if drill:
                # 演練公告（weave device ota publish --drill，版號 drill-…，解析不出來所以版號規則推不了）：和裝置跑的版號不同就推，
                # 但每個節點同一個演練版號只推一次——壞映像開不起來退回舊版、重連時不能再推一次，否則演練變成無限回圈。
                if cur == latest["version"]:
                    self._status(name, board=rec.board, state="up_to_date", version=cur)
                    return
                if self._drill_attempted(name, latest["version"]):
                    self._status(name, board=rec.board, state="drill_done", version=cur, to=latest["version"])
                    return
                self._drill_mark(name, latest["version"])
            # 版號判斷走轉換層 lib（和 Molt 同規則）：release 明確比較新才推。
            # 相等、裝置比較新、或任一邊無法解析（例如開發版 git-sha）都不推。
            elif not should_update(cur, latest["version"]):
                self._status(name, board=rec.board, state="up_to_date", version=cur)
                return
            data = (self.dir / latest["file"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != latest["sha256"]:
                self._status(name, board=rec.board, state="failed", error="公告映像的 sha256 與 latest.json 不符，沒有推送",
                             **{"from": cur, "to": latest["version"]})
                return
            self._status(name, board=rec.board, state="downloading", received=0, total=len(data),
                         **{"from": cur, "to": latest["version"]})
            t = self.rpc_timeout
            r = await self.caller.call(node_id, cap, "begin",
                                       {"version": latest["version"], "size": len(data), "sha256": latest["sha256"]},
                                       timeout=t)
            if not r.get("ok"):
                err = r.get("error") or "begin 被拒絕"
                if err.startswith(DEFERRED):
                    raise OtaDeferred(err)
                raise RuntimeError(err)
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
            self._status(name, board=rec.board, state="rebooting", received=off, total=len(data),
                         **{"from": cur, "to": latest["version"]})
        except OtaDeferred as e:
            # 節點現在不收（電量不夠）：什麼都還沒開始，不用 abort；記成「等電量」、晚點再來（節點下次連上時、或隔 DEFER_RETRY_S 還連著）。演練版號不算推過。
            self._status(name, board=rec.board, state="waiting_battery", error=str(e)[:200], **{"from": cur, "to": latest["version"]})
            if latest.get("drill") is True:
                self._drill_unmark(name, latest["version"])
            self._retry_at[node_id] = time.monotonic() + DEFER_RETRY_S
        except Exception as e:  # noqa: BLE001 節點離線、回絕都只記進度；下次醒來再比對
            self._status(name, board=rec.board, state="failed", error=str(e)[:200],
                         **{"from": cur, "to": latest["version"]})
            try:
                await self.caller.call(node_id, cap, "abort", {}, timeout=5.0)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self.busy.discard(node_id)
