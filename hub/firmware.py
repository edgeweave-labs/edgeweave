"""韌體 OTA 的 Hub 端（B）：公告最新版、節點醒來時比對、經 BorrowLink session 分塊推送、回報進度。

公告放在 <state-dir>/firmware/latest.json（由 `weave device ota publish` 寫入），映像本體也在同目錄。
節點每次完成宣告（node_up）就檢查一次：它宣告了 sys.firmware 且方法齊全、版本和公告不同 → 在同一個
醒著的連線裡 begin → chunk×N → finish；節點驗 sha256 後自己切槽重開機。進度寫
ota-status-<節點名>.json（state／received／total／from／to），trace 也留事件。
失敗只記下來，不重試同一次醒來（下一次醒來會再比對）；節點端失敗一律留舊版。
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

CHUNK = 8192
RPC_TIMEOUT = 30.0


class _Caller(Endpoint):
    """Hub 內部端點：代 FirmwareManager 對節點發 RPC，走和 app 一樣的 Hub 檢查點（同 hub/deploy.py 的做法）。"""
    kind = "app"

    def __init__(self, hub):
        super().__init__(ids.node_id_for("hub-firmware"), "hub-firmware")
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


def read_latest(firmware_dir):
    """公告檔。沒有或壞掉回傳 None（不推送）。"""
    p = Path(firmware_dir) / "latest.json"
    try:
        d = json.loads(p.read_text())
        img = Path(firmware_dir) / d["file"]
        if img.exists() and img.stat().st_size == d["size"]:
            return d
    except (OSError, ValueError, KeyError):
        pass
    return None


class FirmwareManager:
    def __init__(self, hub, firmware_dir):
        self.hub = hub
        self.dir = Path(firmware_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.caller = _Caller(hub)
        self.busy = set()
        hub.register_app(self.caller)
        hub.node_up_hooks.append(self._on_node_up)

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
        latest = read_latest(self.dir)
        if latest is None:
            return
        self.busy.add(node_id)
        cap = decl["id"]
        try:
            st = await self.caller.call(node_id, cap, "status", {})
            cur = st.get("version", "")
            # 版號判斷走轉換層 lib（和 Molt 同規則）：release 明確比較新才推。
            # 相等、裝置比較新、或任一邊無法解析（例如開發版 git-sha）都不推。
            if not should_update(cur, latest["version"]):
                self._status(name, state="up_to_date", version=cur)
                return
            data = (self.dir / latest["file"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != latest["sha256"]:
                self._status(name, state="failed", error="公告映像的 sha256 與 latest.json 不符，沒有推送",
                             **{"from": cur, "to": latest["version"]})
                return
            self._status(name, state="downloading", received=0, total=len(data),
                         **{"from": cur, "to": latest["version"]})
            r = await self.caller.call(node_id, cap, "begin",
                                       {"version": latest["version"], "size": len(data), "sha256": latest["sha256"]})
            if not r.get("ok"):
                raise RuntimeError(r.get("error") or "begin 被拒絕")
            off = 0
            while off < len(data):
                part = data[off:off + CHUNK]
                r = await self.caller.call(node_id, cap, "chunk", {"offset": off, "data": part})
                if not r.get("ok"):
                    raise RuntimeError(r.get("error") or "chunk 被拒絕")
                off += len(part)
                if off % (CHUNK * 16) < CHUNK or off == len(data):
                    self._status(name, state="downloading", received=off, total=len(data),
                                 **{"from": cur, "to": latest["version"]})
            r = await self.caller.call(node_id, cap, "finish", {})
            if not r.get("ok"):
                raise RuntimeError(r.get("error") or "finish 被拒絕")
            self._status(name, state="rebooting", received=off, total=len(data),
                         **{"from": cur, "to": latest["version"]})
        except Exception as e:  # noqa: BLE001 節點離線、回絕都只記進度；下次醒來再比對
            self._status(name, state="failed", error=str(e)[:200])
            try:
                await self.caller.call(node_id, cap, "abort", {}, timeout=5.0)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self.busy.discard(node_id)
