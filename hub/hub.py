"""Hub：BorrowLink Host 端 broker、能力池目錄、RPC 路由、權限檢查點、trace。

核心（Hub 類別）是同步的：端點（Endpoint）有 send_deliver()，Hub 只呼叫它，不管對方是
TCP 上的真節點（ConnEndpoint）還是 Hub 內的 app 代理（apphost.AppEndpoint）。
網路這一層（serve／_handle_conn）只負責 stream binding、session、驗證，然後把指令交給核心。
"""
import asyncio
import hmac
import secrets
import time

import contract
from contract import cbor
from hub import auth as hub_auth
from hub import borrowhttp
from hub import hostrender
from hub import ids
from hub import nightwash
from hub.borrowhttp import BorrowHttp
from hub.blob import BlobError
from hub.broker import Broker
from hub.directory import Directory
from hub import perms
from hub import platformid
from hub.msg import NO_ANSWER, NOT_CONNECTED, WENT_AWAY, too_large
from hub.opslog import TOOL_BOARDS
from hub.perms import Policy
from hub.refusals import Refusals
from hub.storage import Storage, log_error
from hub.trace import Trace
from link import message as M
from link import session, wire

FIRST_MESSAGE_TIMEOUT = 5.0     # 測試會改小
GOODBYE = 2.0            # seconds in which the last messages to a peer have to be out
OUTQ_MAX = 4096
RPC_TIMEOUT = 10.0
ENDED_KEPT = 256                    # how many of them are remembered
# 有些能力的方法本來就慢，不能和一般方法共用 10 秒：sys.firmware 的第一塊要等節點抹整個 OTA 槽（約幾秒），
# finish 要驗整個映像，BLE 上每塊還要多個連線間隔。能力種類 → 秒數（Hub(rpc_timeouts=…) 可以改）。
# photo.library 的 web 來源要查資料、下載縮圖、轉圖（請求之間還要隔幾秒，伺服器叫等就等一次）：主機那一側自己限 50 秒內做完（不然退回本機），Hub 多給一點。
KIND_RPC_TIMEOUT = {"sys.firmware": 60.0, "photo.library": 90.0}
# 會睡的慢面板（display.scene 的 spec 同時宣告 refresh="slow" 與 sleepy＝true，例如 E1002 整頁刷新約 15–20 秒）：節點在連線還開著的時候刷新面板
# （sleep.hold 生效中，見 firmware/node_core 的 early_present_due），刷新期間主迴圈被阻塞，不讀連線、也不回任何請求。
# 這種節點的每一個請求（不只 show：緊跟在 show 之後的 hold、其他 app 的 show 也一樣）都可能碰上刷新，所以逾時不能低於一次刷新的時間；
# 45 秒＝Zephyr 驅動對一次刷新的上限（REFRESH_TIMEOUT 40 秒）再加一點。節點離線時請求會立刻失敗，不用等這麼久。
SLOW_PANEL_RPC_TIMEOUT = 45.0


# What one DELIVER carries over a connection. The Hub asks before it passes something on: a message that does not fit fails alone (an error answer, a refused publish), never the connection.
MAX_PAYLOAD = session.DEFAULT_MAX_MESSAGE - M.DELIVER_HEADER


class Endpoint:
    """Hub 眼中的一個通訊對象。"""
    kind = "node"
    key_id = None                       # which key the connection proved for the device it names (the listener for devices, hub/auth.py `key_id`); None: none
    role = perms.DEVICE                 # who this is for the permission checkpoint (hub/perms.py). Set by the Hub from how the endpoint came to be, never from what the peer says; the least by default
    approved = frozenset()              # the permission classes the owner approved for an installed app (role APP; hub/deploy.py sets it)

    max_payload = None                  # the longest payload of one DELIVER; None = no limit (inside this process)

    def __init__(self, node_id, name):
        self.node_id, self.name = node_id, name
        self.online = True
        self._did = 0
        self.inflight = {}          # delivery id -> (sub key, item seq)
        self.scope = None           # hub/scope.py: set when the endpoint came in with a scoped token (the agent of vibe mode) or is a try-out device; None = full access

    def alloc_id(self):
        self._did = (self._did + 1) & 0xFFFF
        return self._did

    def send_deliver(self, did, source_id, topic, payload):
        raise NotImplementedError

    def send_ack(self, request_id, status):
        pass

    def close(self, reason=None):
        pass


class ConnEndpoint(Endpoint):
    max_payload = MAX_PAYLOAD

    def __init__(self, node_id, name, sess):
        super().__init__(node_id, name)
        self.session = sess
        self.outq = asyncio.Queue(OUTQ_MAX)
        self.writer_task = None

    def _enqueue(self, raw):
        try:
            self.outq.put_nowait(raw)
        except asyncio.QueueFull:
            # 不得靜默丟棄 RELIABLE 訊息：對方跟不上就結束 session
            asyncio.ensure_future(self.session.reset(wire.RESET_LIMIT_EXCEEDED))

    def send_deliver(self, did, source_id, topic, payload):
        self._enqueue(M.encode_deliver(did, source_id, topic, payload))

    def send_ack(self, request_id, status):
        self._enqueue(M.encode_ack(request_id, status))

    async def pump(self):
        try:
            while True:
                raw = await self.outq.get()
                if raw is None:                # 結束標記：前面排隊的都送完了，現在送 DATA_END_STREAM 並關掉
                    await self.session.close()
                    return
                await self.session.send_message(raw)
        except (session.LinkClosed, session.LinkReset, ConnectionError, OSError):
            pass

    def close(self, reason=None):
        self.online = False
        if self.writer_task:
            self.writer_task.cancel()
        asyncio.ensure_future(self.session.close() if reason is None else self.session.reset(reason))


class Rec:
    """registry 裡的一個節點（可能目前離線；離線時仍記得它的 topic，訂閱的 lease 才有意義）。"""

    def __init__(self, node_id, name, board, kind="node"):
        self.node_id, self.name, self.board, self.kind = node_id, name, board, kind
        self.boot_id = ""
        self.caps = []
        self.ep = None


class Pending:
    def __init__(self, caller, caller_rpc, target_id, cap, kind, method, timer, wash=None):
        self.caller, self.caller_rpc, self.target_id = caller, caller_rpc, target_id          # caller: the endpoint that asked, not its name: the next connection of that name asked something else
        self.cap, self.kind, self.method, self.timer = cap, kind, method, timer               # kind: what the capability was when it was called; the device may have declared itself again since
        self.wash = wash                   # 夜間洗白：這則 show 的 refresh 是 full（Hub 加的或 app 自己送的），回覆成功就記下這個節點名稱（hub/nightwash.py）


class Hub:
    def __init__(self, token, trace=None, policy=None, clock=time.monotonic, host="127.0.0.1", port=0,
                 rpc_timeout=RPC_TIMEOUT, max_rx=session.DEFAULT_MAX_RX, keys=None, lan_listen=None, rpc_timeouts=None, night_wash=None, borrow_http=None):
        """keys：{節點名稱: 金鑰 bytes}。lan_listen：(位址, port)，另外在區網位址開一個只收 HMAC 認證節點的監聽（預設關；
        一定要有 keys，位址不可以是「所有介面」）。127.0.0.1 上的 token 監聽照舊，給本機的工具與 app 用。
        night_wash：hub.nightwash.NightWash（每天夜間對支援局部刷新的螢幕送一次 refresh=full）；None＝不做（測試的預設，免得結果看牆上時間；
        `weave hub` 與正式場 `weave deploy serve` 會裝上）。
        borrow_http：借網路（BorrowLink HTTP profile，hub/borrowhttp.py）。None＝開了區網監聽就自動用預設的（標準函式庫的 upstream）；傳一個 BorrowHttp（例如換掉 upstream 的測試用）＝用它；
        False＝不借。只有區網監聽（HMAC）收這種 session，token 監聽一律 RESET: UNSUPPORTED_PROFILE。"""
        self.c = contract.load()
        self.ck = contract.checker()
        self.token = token
        self.hub_id = ids.node_id_for(ids.HUB_NAME)
        self.trace = trace or Trace(node_id=self.hub_id)
        if self.trace.node_id is None:
            self.trace.node_id = self.hub_id
        self.policy = policy or Policy(self.c["permissions"])
        self.clock = clock
        self.host, self.port = host, port
        self.rpc_timeout = rpc_timeout
        self.scopes = {}            # scoped token -> hub/scope.Scope (the agent of vibe mode; in memory only)
        self.scope_of_device = lambda name: None      # the scope a device of this name has from the moment it comes in (hub/scope.py TryOutScope); the Deployer says which
        self.rpc_timeouts = dict(KIND_RPC_TIMEOUT if rpc_timeouts is None else rpc_timeouts)
        self.slow_panel_rpc_timeout = SLOW_PANEL_RPC_TIMEOUT
        self.first_message_timeout = FIRST_MESSAGE_TIMEOUT
        self.max_rx = max_rx
        self.broker = Broker()
        self.directory = Directory(MAX_PAYLOAD)
        self.registry = {}                 # node_id -> Rec
        self.refusals = Refusals(contract.version())      # devices whose declaration was refused, and why (hub/refusals.py)
        self.pending = {}                  # hub rpc id -> Pending
        self._ended = {}                  # hub rpc -> Pending of the last calls that ended without the device's answer (the caller left, or the time was up)
        self._rpc_seq = 0
        self._mid = 0
        self._server = None
        self.keys = hub_auth.KeyTable(keys or {})
        self.lan = lan_listen
        self.borrow_http = borrow_http if borrow_http is not None else (BorrowHttp() if lan_listen is not None else None)
        if self.borrow_http is False:
            self.borrow_http = None
        if self.borrow_http is not None:
            self.borrow_http.attach(self)
        self.lan_port = None
        self._lan_server = None
        if lan_listen is not None:
            hub_auth.check_listen(lan_listen[0], keys)
        self._tasks = set()
        self.listeners = []                # 目錄變動的 callback（apphost 用）
        self.node_up_hooks = []            # 節點完成宣告時的 callback（ep, manifest）；韌體 OTA 用
        self.rpc_done = {}                 # node id of a caller (an app, a device, a tool) -> when it last got the answer of a call to a device (self.clock); hub/deployschedule.py asks whether an app is still at work
        self.rpc_last = {}                 # 節點 id → 最近一次對它轉送請求、或它回覆完成的時間（self.clock）；hub/settle.py 用它判斷「沒有更多東西要送」
        self.storage = Storage(on_error=self._storage_error)      # every file the Hub writes while it runs (hub/storage.py): the event loop never waits for the disk
        self.policy.devices.storage = self.storage
        self.night_wash = night_wash
        if night_wash is not None:
            night_wash.storage = self.storage
        self.rpc_gates = []                # RPC 檢查點：gate(ep, rec, decl, method, args) → None（照常）｜{"reply": 結果}（在 Hub 就回覆）｜{"forward": (能力 id, 方法, 參數)}（改送這個）；螢幕排程用
        self.deliver_filters = []          # app 收數據前的過濾：f(ep, source_id, topic) → True＝不送給這個 app；螢幕排程借走換頁鍵用
        self.control = None                # hub.control（管理介面）；由 hub/control.py 的 HubControl 掛上
        self.devbind = None                # hub.bind（裝置上的 app 綁定能力、以 app 為單位的權限）；由 hub/devbind.py 的 DeviceBinder 掛上
        self.platform = None               # hub.platformid.identity() of the start; hub.json carries it too
        self.ops = None                    # hub.opslog.OpsLog：主人的工具（CLI、工作台）對裝置做的每個操作（ops.jsonl）；有狀態目錄的 Live Hub 才掛上
        self.crash_hooks = []              # nodehealth 存好一筆異常重開機紀錄時的 callback（節點名, 紀錄）；韌體的 rejected 記錄用它連上當機證據
        self.trial_hooks = []              # hub/triallog.py 存好一次試開機的 log 時的 callback（節點名, 索引那一筆）；韌體的 rejected 記錄用它連上試開機 log
        self.node_down_hooks = []          # 節點下線時的 callback（ep）；devbind 忘掉它綁著的 app
        self.T = self.c["topics"]

    # ================================================================ 網路

    def scope_for(self, token):
        """The Scope of a scoped token, or None (constant-time comparison)."""
        found = None
        for t, scope in self.scopes.items():
            if hmac.compare_digest(token.encode(), t.encode()):
                found = scope
        return found

    def mint_scope(self, scope):
        """A new scoped token for `scope` (in memory only)."""
        token = secrets.token_hex(16)
        self.scopes[token] = scope
        return token

    def revoke_scopes(self, app):
        """Take back every scoped token of an app and end the connections that came in with one. Returns how many tokens."""
        gone = [t for t, s in self.scopes.items() if s.app == app]
        for t in gone:
            del self.scopes[t]
        for rec in list(self.registry.values()):
            ep = rec.ep
            if ep is not None and getattr(ep, "scope", None) is not None and ep.scope.app == app:
                ep.close(wire.RESET_SECURITY_ERROR)
        return len(gone)

    async def start(self):
        self.platform = platformid.identity()          # which platform this process runs, as it was at the start (hub/platformid.py)
        self._server = await asyncio.start_server(self._handle_conn, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        self.trace.emit("hub_listen", host=self.host, port=self.port, platform=self.platform)
        if self.lan is not None:
            self._lan_server = await asyncio.start_server(lambda r, w: self._handle_conn(r, w, "hmac"), self.lan[0], self.lan[1])
            self.lan_port = self._lan_server.sockets[0].getsockname()[1]
            self.trace.emit("hub_listen", host=self.lan[0], port=self.lan_port, auth="hmac")
        self._after_directory_change()        # 先發布一次（空的）目錄，晚到的訂閱者才有東西可拿
        return self.port

    async def stop(self):
        if self.control is not None:
            self.control.close()
        if self._server:
            self._server.close()
        if self._lan_server:
            self._lan_server.close()
        for rec in list(self.registry.values()):
            if rec.ep is not None and rec.kind == "node":
                rec.ep.close()
        for p in list(self.pending.values()):
            p.timer.cancel()
        self.pending.clear()
        if self.ops is not None:
            self.ops.close()
        for t in list(self._tasks):
            t.cancel()
        await self._end_connections([s for s in (self._server, self._lan_server) if s])
        await self.storage.settled()                 # what was handed over is on the disk before the Hub is gone
        self.trace.emit("hub_stop")

    @staticmethod
    async def _end_connections(servers):
        """What is on its way to a peer still goes out, for GOODBYE seconds. One that takes nothing any more (a device that fell asleep in the middle of a picture) is cut then: closing alone would last
        as long as TCP tries, a quarter of an hour."""
        for s in servers:
            s.close_clients()                        # before anything else has a turn: every peer sees the same end, the connection is gone
        try:
            await asyncio.wait_for(asyncio.gather(*(s.wait_closed() for s in servers)), GOODBYE)
        except asyncio.TimeoutError:
            for s in servers:
                s.abort_clients()
            await asyncio.gather(*(s.wait_closed() for s in servers))

    def _storage_error(self, what, error):
        """Something could not be stored: on the trace (the workbench shows it), and in the log because the trace may lie on the same disk."""
        log_error(what, error)
        self.trace.emit("storage_error", file=what, error="%s: %s" % (type(error).__name__, str(error)[:200]))

    async def _handle_conn(self, reader, writer, mode="token"):
        task = asyncio.current_task()
        self._tasks.add(task)
        peer = None
        try:
            try:
                profiles = (wire.PROFILE_MESSAGE, wire.PROFILE_HTTP) if mode == "hmac" and self.borrow_http is not None else (wire.PROFILE_MESSAGE,)
                sess = await session.respond(reader, writer, self.hub_id, max_rx=self.max_rx, profiles=profiles)
            except (session.LinkReset, session.LinkClosed, asyncio.TimeoutError, wire.WireError) as e:
                self.trace.emit("link_rejected", reason=str(e) or type(e).__name__)
                writer.close()
                return
            self.trace.emit("link_up", node_id=sess.peer_node_id, xid=sess.xid, profile="http" if sess.profile == wire.PROFILE_HTTP else "message",
                            delivery="reliable", max_rx_payload=sess.peer_max_rx)
            if sess.profile == wire.PROFILE_HTTP:                 # borrowing the Hub's network: one request, one answer, no node joins the pool
                sess.max_message = borrowhttp.MAX_REQUEST
                await self.borrow_http.serve(self, sess)
                return
            ep = await self._first_message(sess, mode)
            if ep is None:
                return
            peer = ep
            await self._serve(ep)
        except asyncio.CancelledError:
            pass
        finally:
            if peer is not None:
                self.node_down(peer)
            self._tasks.discard(task)
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def _first_message(self, sess, mode="token"):
        """session 建立後的第一則訊息必須是帶 token 的宣告（docs/stream-binding.md §4）；
        區網監聽（mode＝hmac）則先做 HMAC 挑戰—回應認證（docs/auth.md），通過才收宣告。"""
        authed = None
        if mode == "hmac":
            proved = await hub_auth.hub_handshake(self, sess, self.first_message_timeout)
            if proved is None:
                return None
            authed, key = proved
            key_id = hub_auth.key_id(key)
            owners = await self.policy.devices.proved(authed, key_id)      # may wait for the disk, so it comes before anything is decided about this connection
        async def deny(reason, why):
            self.trace.emit("link_rejected", node_id=sess.peer_node_id, reason=why)
            await sess.reset(reason)
            return None
        try:
            raw = await asyncio.wait_for(sess.recv_message(), self.first_message_timeout)
        except (session.LinkReset, session.LinkClosed, asyncio.TimeoutError):
            self.trace.emit("link_rejected", node_id=sess.peer_node_id, reason="沒有在時限內送出宣告")
            await sess.close()
            return None
        try:
            cmd = M.decode(raw)
        except M.MessageError as e:
            return await deny(wire.RESET_SECURITY_ERROR, "第一則訊息不合格式：%s" % e)
        if cmd["cmd"] != "PUBLISH" or cmd["topic"] != self.T["manifest"]:
            return await deny(wire.RESET_SECURITY_ERROR, "第一則訊息不是能力宣告")
        try:
            manifest, declared = self._check_manifest_payload(cmd["payload"])
        except (cbor.CborError, ValueError) as e:
            self._note_refused(cmd["payload"], e, authed)
            return await deny(wire.RESET_REJECTED, "宣告不合契約：%s" % e)
        if mode == "hmac":
            if manifest["name"] != authed:
                return await deny(wire.RESET_SECURITY_ERROR, "宣告的名稱和認證通過的節點不同")
        elif self._is_token(manifest["auth"]):
            scope = None
        else:
            scope = self.scope_for(manifest["auth"])
            if scope is None:
                return await deny(wire.RESET_SECURITY_ERROR, "token 不符")
            if manifest["caps"]:
                return await deny(wire.RESET_SECURITY_ERROR, "窄權限的 token 只能用在沒有能力的工具連線")
        if mode == "hmac" and any(d["kind"] == "sim.control" for d in manifest["caps"]):
            return await deny(wire.RESET_SECURITY_ERROR, "區網上的連線不能宣告 sim.control（實體裝置不能假冒模擬裝置）")
        if manifest["node_id"] != sess.peer_node_id:
            return await deny(wire.RESET_SECURITY_ERROR, "宣告的 node_id 和 HELLO 不同")
        rec = self.registry.get(sess.peer_node_id)
        for r in self.registry.values():
            if r.name == manifest["name"] and r.node_id != sess.peer_node_id:
                return await deny(wire.RESET_REJECTED, "名稱 %s 已屬於別的 node_id" % manifest["name"])
        full = self._no_room(manifest)
        if full is not None:
            self._note_refused(cmd["payload"], full, manifest["name"])
            return await deny(wire.RESET_REJECTED, "宣告放不進裝置清單：%s" % full)
        ep = ConnEndpoint(sess.peer_node_id, manifest["name"], sess)
        ep.scope = scope if mode != "hmac" else None
        ep.contract_version = declared
        if mode == "hmac":
            ep.key_id = key_id
            if not owners:
                self.trace.emit("owner_device_other", name=ep.name, problem=self.policy.devices.problem)
        ep.owner_tool = mode == "token"                  # proved the Hub's token on the local listener; node_up takes it back when it declares a capability
        ep.tool = manifest["board"] if mode == "token" and manifest["board"] in TOOL_BOARDS and not manifest["caps"] else None      # the owner's own tool (hub/opslog.py)
        ep.scope = ep.scope or self.scope_of_device(ep.name)
        if rec is not None and rec.ep is not None:       # 同一節點重連：舊的連線視為已死
            self.trace.emit("node_replaced", node_id=ep.node_id, name=ep.name)
            old = rec.ep
            self.node_down(old)
            old.close(wire.RESET_BUSY)
        ep.send_ack(cmd["message_id"], M.ACK_ACCEPTED)
        ep.writer_task = asyncio.ensure_future(ep.pump())
        self.node_up(ep, manifest)
        self._flush_mailboxes(ep)
        return ep

    async def _end_our_stream(self, ep):
        """排在已經排隊的訊息後面送出本方向的 DATA_END_STREAM（PROTOCOL.md §8），等寫出去才返回。"""
        if not isinstance(ep, ConnEndpoint) or ep.writer_task is None:
            return
        try:
            ep.outq.put_nowait(None)
            await asyncio.wait_for(asyncio.shield(ep.writer_task), GOODBYE)
        except (asyncio.QueueFull, asyncio.TimeoutError):
            await ep.session.close()

    async def _serve(self, ep):
        sess = ep.session
        while True:
            try:
                raw = await sess.recv_message()
            except session.LinkClosed:
                self.trace.emit("link_down", node_id=ep.node_id, name=ep.name, how="closed")
                await self._end_our_stream(ep)    # 對方先結束了它的方向：我們這個方向也要送 DATA_END_STREAM 再關
                return
            except session.LinkReset as e:
                self.trace.emit("link_down", node_id=ep.node_id, name=ep.name, how="reset", detail=str(e))
                return
            try:
                cmd = M.decode(raw)
            except M.MessageError as e:
                self.trace.emit("protocol_error", node_id=ep.node_id, name=ep.name, detail=str(e))
                await sess.reset(wire.RESET_PROTOCOL_ERROR)
                return
            self.handle_command(ep, cmd)

    # ================================================================ 指令分派（核心入口）

    def handle_command(self, ep, cmd):
        c = cmd["cmd"]
        if c == "SUBSCRIBE":
            st = self.subscribe(ep, cmd["source_node_id"], cmd["topic"], cmd["lease_seconds"], cmd["queue_policy"])
            ep.send_ack(cmd["request_id"], st)
        elif c == "UNSUBSCRIBE":
            ok = self.broker.unsubscribe(ep.node_id, cmd["source_node_id"], cmd["topic"])
            self.trace.emit("unsubscribe", node_id=ep.node_id, name=ep.name, source=self._name_of(cmd["source_node_id"]),
                            topic=cmd["topic"], status="ACCEPTED" if ok else "REJECTED")
            ep.send_ack(cmd["request_id"], M.ACK_ACCEPTED if ok else M.ACK_REJECTED)
        elif c == "PUBLISH":
            st = self.publish(ep, cmd["topic"], cmd["payload"])
            ep.send_ack(cmd["message_id"], st)
        elif c == "ACK":
            self.ack(ep, cmd["request_id"])
        else:   # DELIVER 只有 Host 會送
            self.trace.emit("protocol_error", node_id=ep.node_id, name=ep.name, detail="節點不該送 DELIVER")
            if isinstance(ep, ConnEndpoint):
                asyncio.ensure_future(ep.session.reset(wire.RESET_PROTOCOL_ERROR))

    # ================================================================ 節點上線／下線

    def _check_manifest_payload(self, payload):
        """(manifest, declared contract_version). A node that declares a contract_version newer than ours may carry fields we do not know: they are
        ignored (logged once), see the evolution rule in the SDK's docs/capability-contract.md. Everything else stays strict."""
        raw = cbor.loads(payload)
        declared = contract.declared_version(raw)
        peer = raw.get("name") if isinstance(raw, dict) and isinstance(raw.get("name"), str) else None
        return self.ck.for_peer(peer, declared).check("Manifest", raw), declared

    def _is_token(self, auth):
        return isinstance(auth, str) and hmac.compare_digest(auth.encode("utf-8", "replace"), self.token.encode())

    def _note_refused(self, payload, why, name=None):
        """Remember a refused declaration under the device's name, only for a peer that has authenticated: `name` is the one its key (or its accepted connection) proves;
        without it the declaration itself must carry the Hub's token, else nothing is written."""
        try:
            raw = cbor.loads(payload)
        except (cbor.CborError, ValueError):
            raw = None
        if name is None:
            if not isinstance(raw, dict) or not self._is_token(raw.get("auth")):
                return
            name = raw.get("name")
        self.refusals.device(name, raw, why)

    def _peer_ck(self, ep):
        """The checker for what this node sends (its declared contract_version decides whether unknown fields are tolerated)."""
        return self.ck.for_peer(ep.name, getattr(ep, "contract_version", None))

    def _name_of(self, node_id):
        if node_id == self.hub_id:
            return ids.HUB_NAME
        r = self.registry.get(node_id)
        return r.name if r else ids.fmt_id(node_id)

    def check_manifest(self, manifest):
        """逐項檢查能力宣告；回傳 (通過的 caps, [{"id", "kind", "reason", "unknown"}])；unknown＝契約裡沒有這種能力（不是規格寫錯）。"""
        good, bad, seen, topics = [], [], set(), set()
        for d in manifest["caps"]:
            cid = d["id"]
            why, unknown = None, False
            cdef = self.c["capabilities"].get(d["kind"])
            if cid in seen:
                why = "能力 id 重複"
            elif cdef is None:
                why, unknown = "契約裡沒有這種能力 %s" % d["kind"], True
            else:
                try:
                    spec = self.ck.fields(cdef["spec"], d["spec"], "spec")
                except ValueError as e:
                    why = "規格不合契約：%s" % e
                if why is None:
                    over = self.ck.limits(d["kind"], spec)
                    if over:
                        why = "規格超出界限：" + "、".join("%s=%s（%s）" % (f, p["got"], " ".join("%s %s" % (k, v) for k, v in p.items() if k != "got")) for f, _, p in over)
                if why is None:
                    extra = [m for m in d["methods"] if m not in cdef["methods"]]
                    if extra:
                        why = "宣告了契約沒有的方法 %s" % extra
                if why is None:
                    for dn, topic in d["data"].items():
                        if dn not in cdef["data"]:
                            why = "宣告了契約沒有的數據點 %s" % dn
                        elif topic < self.T["data_first"] or topic > 0xFFFF:
                            why = "數據點 %s 的 topic 不在 0x0100–0xFFFF" % dn
                        elif topic in topics:
                            why = "topic 0x%04x 重複" % topic
                        else:
                            topics.add(topic)
                        if why:
                            break
            seen.add(cid)
            if why:
                bad.append({"id": cid, "kind": d["kind"], "reason": why, "unknown": unknown})
            else:
                good.append({"id": cid, "kind": d["kind"], "spec": spec, "data": d["data"], "methods": d["methods"]})
        return good, bad

    def _no_room(self, manifest):
        """Why the directory cannot hold what this device declares (hub/directory.py `no_room`), or None. Asked before the device comes in: the directory always fits into the one message that
        carries it, so a declaration out of all proportion costs its own device the place and no other."""
        good, _ = self.check_manifest(manifest)
        return self.directory.no_room(manifest["node_id"], manifest["name"], manifest["board"], good, manifest["boot_id"]) if good else None

    def node_up(self, ep, manifest):
        good, bad = self.check_manifest(manifest)
        if manifest["caps"]:
            ep.owner_tool = False                    # something that offers capabilities is a device, also after it takes them back
        ep.role = perms.OWNER if getattr(ep, "owner_tool", False) else perms.DEVICE
        for x in bad:
            self.trace.emit("cap_rejected", node_id=ep.node_id, name=ep.name, cap=x["id"], reason=x["reason"])
        self.refusals.clear(ep.name)                 # this declaration passed; what is left to say is about single capabilities
        if bad:
            self.refusals.caps(ep.name, manifest, bad)
        rec = self.registry.get(ep.node_id) or Rec(ep.node_id, ep.name, manifest["board"])
        rec.name, rec.board, rec.boot_id, rec.caps, rec.ep = ep.name, manifest["board"], manifest["boot_id"], good, ep
        self.registry[ep.node_id] = rec
        changed = True
        if good:
            self.directory.set_node(ep.node_id, ep.name, rec.board, good, rec.boot_id)
        else:                            # 沒有任何能力的節點（CLI 之類的工具）不進能力池
            changed = self.directory.remove_node(ep.node_id)
        self.trace.emit("manifest", node_id=ep.node_id, name=ep.name, board=rec.board, boot_id=rec.boot_id,
                        caps=[{"id": g["id"], "kind": g["kind"]} for g in good])
        if changed:
            self._after_directory_change()
        for cb in list(self.node_up_hooks):
            try:
                cb(ep, manifest)
            except Exception as e:  # noqa: BLE001 hook 壞掉不能拖垮宣告處理
                self.trace.emit("node_up_hook_error", node_id=ep.node_id, error=str(e)[:200])

    def register_app(self, ep):
        rec = Rec(ep.node_id, ep.name, "app", kind="app")
        rec.ep = ep
        self.registry[ep.node_id] = rec
        self.trace.emit("app_up", node_id=ep.node_id, name=ep.name)

    def unregister_app(self, ep):
        self.broker.link_down(ep.node_id)
        self.rpc_done.pop(ep.node_id, None)
        self._drop_calls_of(ep)
        r = self.registry.get(ep.node_id)
        if r and r.ep is ep:
            r.ep = None
        ep.online = False
        self.trace.emit("app_down", node_id=ep.node_id, name=ep.name)

    def node_down(self, ep):
        rec = self.registry.get(ep.node_id)
        if rec is None or rec.ep is not ep:
            return
        rec.ep = None
        ep.online = False
        self.broker.link_down(ep.node_id)
        for cb in list(self.node_down_hooks):
            try:
                cb(ep)
            except Exception as e:  # noqa: BLE001 hook 壞掉不能拖垮下線處理
                self.trace.emit("node_down_hook_error", node_id=ep.node_id, error=str(e)[:200])
        if self.directory.remove_node(ep.node_id):
            self.trace.emit("node_down", node_id=ep.node_id, name=ep.name)
            self._after_directory_change()
        # 還在等這個節點回覆的 RPC：回報「離線」
        for hid in [h for h, p in self.pending.items() if p.target_id == ep.node_id]:
            self._finish_pending(hid, ok=False, error="offline: " + WENT_AWAY)
        self.rpc_done.pop(ep.node_id, None)
        self._drop_calls_of(ep)

    def _drop_calls_of(self, ep):
        """The caller is gone: the device got its calls, but nobody hears the answers any more. The trace says so (`rpc_dropped`), so that every call that was
        passed on ends with an event: whoever counts what is still under way (hub/quiet.py) would wait for these for ever."""
        for hid in [h for h, p in self.pending.items() if p.caller is ep]:
            p = self.pending.pop(hid)
            p.timer.cancel()
            self._over(hid, p)
            self.trace.emit("rpc_dropped", node_id=p.target_id, caller=ep.name, target=self._name_of(p.target_id), cap=p.cap, method=p.method, rpc=p.caller_rpc,
                            hub_rpc=hid, reason="the caller left before the answer")
            if self.ops is not None:
                self.ops.finish(ep, p.caller_rpc, None, error="the caller left before the answer")

    def _after_directory_change(self):
        snap = self.directory.snapshot()
        self.trace.emit("directory", rev=snap["rev"],
                        nodes=[{"name": n["name"], "caps": [c["kind"] for c in n["caps"]]} for n in snap["nodes"]])
        self._publish_from(self.hub_id, self.T["directory"], cbor.dumps(snap))
        for cb in list(self.listeners):
            cb()

    def _flush_mailboxes(self, ep):
        for sub, item in self.broker.pending(ep.node_id, self.clock()):
            self._deliver(ep, sub, item)

    # ================================================================ 訂閱

    def _topic_info(self, source_id, topic):
        """(cap decl, 數據點名) 或 None。"""
        rec = self.registry.get(source_id)
        if rec is None:
            return None
        for d in rec.caps:
            for dn, t in d["data"].items():
                if t == topic:
                    return d, dn
        return None

    def permission_error(self, ep, category, cap, action, target="hub", app=None, quiet=False, subject=None, owner_decision=False, replaces=None):
        """The permission checkpoint of everything an endpoint asks for: None when allowed, else the error of the reply. The decision is hub/perms.py `Policy.decide`; this says who is asking.
        `app`: the app identity of the request (an app on a device; its own answer was checked by hub/devbind.py `check` first). `quiet`: no trace event (read-only methods that clients poll). `owner_decision`: the contract says the method is the owner's to call. `replaces`: the app the owner named that the call would replace (`Policy.replaces`)."""
        if subject is None:
            subject = perms.device_app("app:%s@%s" % (app["id"], ep.name), category) if app is not None else perms.Subject(ep.role, ep.name, ep.approved)
        ok, mode = self.policy.decide(category, subject, owner_decision, replaces, owners_tool=(cap, action) in perms.OWNERS_CALLS)
        if not quiet:
            self.trace.emit("perm", subject=subject.name, category=category, cap=cap, action=action, target=target, mode=mode, decision="allow" if ok else "deny")
        return None if ok else perms.why_refused(self.c["permissions"][category], category, mode, subject, replaces)

    def subscribe(self, ep, source_id, topic, lease, policy):
        src = self._name_of(source_id)
        status = M.ACK_ACCEPTED
        why = ""
        if source_id == self.hub_id:
            if topic != self.T["directory"]:
                status, why = M.ACK_REJECTED, "Hub 只發布目錄"
            elif (err := self.permission_error(ep, "read", "directory", "subscribe")) is not None:
                status, why = M.ACK_NOT_AUTHORIZED, err
        elif source_id not in self.registry:
            status, why = M.ACK_UNKNOWN_SOURCE, "沒有這個節點"
        else:
            info = self._topic_info(source_id, topic)
            if info is None:
                status, why = M.ACK_REJECTED, "這個節點沒有宣告 topic 0x%04x" % topic
            else:
                decl, dn = info
                cat = self.c["capabilities"][decl["kind"]]["permission"]
                if getattr(ep, "scope", None) is not None and ep.scope.check_subscribe(src, decl["kind"]) is not None:
                    err = "窄權限的連線（hub/scope.py）"
                    self.trace.emit("scope_denied", name=ep.name, target=src, cap=decl["kind"], method="subscribe:" + dn)
                elif self.devbind is not None and ep.node_id in self.devbind.bound:      # the app the device has bound is the one asking (hub/devbind.py; the class's mode is part of that decision)
                    err = self.devbind.check(ep, None, cat, decl["kind"], "subscribe:" + dn)
                else:
                    err = self.permission_error(ep, cat, decl["kind"], "subscribe:" + dn, src)
                if err is not None:
                    status, why = M.ACK_NOT_AUTHORIZED, err
        first = []
        if status == M.ACK_ACCEPTED:
            status, first = self.broker.subscribe(ep.node_id, source_id, topic, lease, policy, self.clock())
        self.trace.emit("subscribe", node_id=ep.node_id, name=ep.name, source=src, topic=topic,
                        lease=lease, policy=M.QUEUE_NAMES.get(policy), status=M.ACK_NAMES[status], why=why)
        if status == M.ACK_ACCEPTED and first:
            # ACK 要先於第一筆 DELIVER 到達：呼叫端會先 send_ack，所以這裡延後一個 loop 週期
            sub = self.broker.subs[(ep.node_id, source_id, topic)]
            asyncio.get_event_loop().call_soon(lambda: [self._deliver(ep, sub, it) for it in first if ep.online])
        return status

    # ================================================================ 發布

    def publish(self, ep, topic, payload):
        T = self.T
        if topic == T["manifest"]:
            return self._republish_manifest(ep, payload)
        if topic == T["rpc_request"]:
            return self._rpc_request(ep, payload)
        if topic == T["rpc_reply"]:
            return self._rpc_reply(ep, payload)
        if topic < T["data_first"]:
            self.trace.emit("publish", node_id=ep.node_id, name=ep.name, topic=topic, status="REJECTED", why="保留 topic 不能發布")
            return M.ACK_REJECTED
        info = self._topic_info(ep.node_id, topic)
        if info is None:
            self.trace.emit("publish", node_id=ep.node_id, name=ep.name, topic=topic, status="REJECTED", why="沒宣告的數據點")
            return M.ACK_REJECTED
        decl, dn = info
        if len(payload) > MAX_PAYLOAD:               # it came in (PUBLISH has the shorter header) and cannot go out
            self.trace.emit("publish", node_id=ep.node_id, name=ep.name, topic=topic, cap=decl["id"], data=dn, status="NO_CAPACITY", why=too_large(len(payload), MAX_PAYLOAD))
            return M.ACK_NO_CAPACITY
        dtype = self.c["capabilities"][decl["kind"]]["data"][dn]["type"]
        try:
            value = self._peer_ck(ep).check(dtype, cbor.loads(payload))
        except (cbor.CborError, ValueError) as e:
            self.trace.emit("publish", node_id=ep.node_id, name=ep.name, topic=topic, cap=decl["id"], data=dn,
                            status="REJECTED", why="數據不合契約：%s" % e)
            return M.ACK_REJECTED
        st = self._publish_from(ep.node_id, topic, payload)
        self.trace.emit("publish", node_id=ep.node_id, name=ep.name, topic=topic, cap=decl["id"], data=dn,
                        value=value, status=M.ACK_NAMES[st])
        return st

    def _publish_from(self, source_id, topic, payload):
        def online(n):
            r = self.registry.get(n)
            return r is not None and r.ep is not None and r.ep.online
        st, outs = self.broker.publish(source_id, topic, payload, self.clock(), online)
        for sub, item, now in outs:
            if now:
                self._deliver(self.registry[sub.subscriber].ep, sub, item)
        return st

    def _deliver(self, ep, sub, item):
        did = ep.alloc_id()
        if sub.policy != M.QUEUE_ONLINE_ONLY:
            ep.inflight[did] = (sub.key, item.seq)
        ep.send_deliver(did, sub.source, sub.topic, item.payload)
        if sub.topic >= self.T["data_first"]:
            self.trace.emit("deliver", node_id=ep.node_id, name=ep.name, source=self._name_of(sub.source), topic=sub.topic)

    def ack(self, ep, did):
        ent = ep.inflight.pop(did, None)
        if ent:
            self.broker.ack(*ent)

    def _republish_manifest(self, ep, payload):
        try:
            manifest, ep.contract_version = self._check_manifest_payload(payload)
        except (cbor.CborError, ValueError) as e:
            self._note_refused(payload, e, ep.name)
            self.trace.emit("manifest_rejected", node_id=ep.node_id, name=ep.name, reason=str(e))
            return M.ACK_REJECTED
        if manifest["node_id"] != ep.node_id or manifest["name"] != ep.name:
            self.trace.emit("manifest_rejected", node_id=ep.node_id, name=ep.name, reason="身分與連線不符")
            return M.ACK_NOT_AUTHORIZED
        full = self._no_room(manifest)
        if full is not None:
            self._note_refused(payload, full, ep.name)
            self.trace.emit("manifest_rejected", node_id=ep.node_id, name=ep.name, reason=full)
            return M.ACK_REJECTED
        self.node_up(ep, manifest)
        return M.ACK_ACCEPTED

    # ================================================================ RPC

    def _send_reply(self, caller, caller_rpc, source_id, ok, result=None, error=None):
        """Answer a call. `caller` is the endpoint that asked. Only it gets the answer: a tool that connects again under its name starts its call ids over, and an old
        answer would settle whatever call has that id now."""
        rec = self.registry.get(caller.node_id)
        there = rec is not None and rec.ep is caller and caller.online
        payload = None
        if there:
            payload = cbor.dumps({"id": caller_rpc, "ok": True, "result": result} if ok else {"id": caller_rpc, "ok": False, "error": error})
            if caller.max_payload is not None and len(payload) > caller.max_payload:
                ok, result, error = False, None, too_large(len(payload), caller.max_payload)
                payload = cbor.dumps({"id": caller_rpc, "ok": False, "error": error})
        if self.ops is not None:                         # every answer to every request passes here, whether a device or the Hub itself gives it
            self.ops.finish(caller, caller_rpc, ok, result, error)
        if there:
            caller.send_deliver(caller.alloc_id(), source_id, self.T["rpc_reply"], payload)

    def _rpc_request(self, ep, payload):
        try:
            req = self.ck.check("RpcRequest", cbor.loads(payload))
        except (cbor.CborError, ValueError) as e:
            self.trace.emit("rpc_rejected", node_id=ep.node_id, name=ep.name, reason=str(e))
            return M.ACK_REJECTED
        if self.ops is not None and getattr(ep, "tool", None) and req.get("app") is None:
            self.ops.begin(ep, req)
        scope = getattr(ep, "scope", None)
        if req["to"] == self.hub_id and scope is not None:             # 窄權限的連線（hub/scope.py）：只准清單上的那幾個
            bad = scope.check_hub(req)
            if bad is not None:
                self.trace.emit("rpc_request", status="failed", error=bad, node_id=ep.node_id, name=ep.name, caller=ep.name, target="hub", cap=req["cap"], method=req["method"], rpc=req["id"])
                self.trace.emit("scope_denied", name=ep.name, target="hub", cap=req["cap"], method=req["method"])
                self._send_reply(ep, req["id"], self.hub_id, False, error=bad)
                return M.ACK_ACCEPTED
        if req["to"] == self.hub_id and self.control is not None:      # 對 Hub 自己的呼叫（hub.control、hub.apps、hub.bind…）
            if req.get("app") is not None and self.devbind is not None:
                kind = self.devbind.kind_of(req["to"], req["cap"])
                bad = self.devbind.check(ep, req["app"], self.c["capabilities"][kind]["permission"], kind, req["method"]) if kind else None
                if bad is not None:
                    self.trace.emit("rpc_request", status="failed", error=bad, node_id=ep.node_id, name=ep.name, caller=ep.name, target="hub", cap=req["cap"], method=req["method"], rpc=req["id"])
                    self._send_reply(ep, req["id"], self.hub_id, False, error=bad)
                    return M.ACK_ACCEPTED
            return self.control.handle_rpc(ep, req)
        base = dict(node_id=ep.node_id, name=ep.name, caller=ep.name, target=self._name_of(req["to"]),
                    cap=req["cap"], method=req["method"], rpc=req["id"])

        def fail(msg):
            self.trace.emit("rpc_request", status="failed", error=msg, **base)
            self._send_reply(ep, req["id"], self.hub_id, False, error=msg)
            return M.ACK_ACCEPTED

        rec = self.registry.get(req["to"])
        if rec is None or rec.kind != "node" or rec.ep is None or not rec.ep.online:
            return fail("offline: " + NOT_CONNECTED)
        decl = next((d for d in rec.caps if d["id"] == req["cap"]), None)
        if decl is None:
            return fail("no_such_capability: 節點 %s 沒有能力 %s" % (rec.name, req["cap"]))
        if req["method"] not in decl["methods"]:
            return fail("no_such_method: %s 沒宣告方法 %s" % (decl["kind"], req["method"]))
        if scope is not None:
            bad = scope.check_node(rec, decl["kind"], req["method"])
            if bad is not None:
                self.trace.emit("scope_denied", name=ep.name, target=rec.name, cap=req["cap"], method=req["method"])
                return fail(bad)
        mdef = self.c["capabilities"][decl["kind"]]["methods"][req["method"]]
        blobs = self.control.extensions.get("blob") if self.control is not None else None
        if blobs is not None:                                   # a handle of a blob the device sent (hub/blob.py) becomes the bytes it stands for: the provider sees plain bytes
            try:
                req = {**req, "args": blobs.take(ep.node_id, req["args"])}
            except BlobError as e:
                return fail(str(e))
        try:
            args = self.ck.fields(mdef["args"], req["args"], "args")
        except ValueError as e:
            return fail("bad_args: %s" % e)
        bad = self._call_error(ep, req, decl["kind"], req["method"], args, rec.name)
        if bad is not None:
            return fail(bad)
        gated = self._gate_rpc(ep, rec, decl, req["method"], args)
        if gated is not None and "reply" in gated:
            self.trace.emit("rpc_request", status="held", **base)
            self._send_reply(ep, req["id"], self.hub_id, True, gated["reply"])
            return M.ACK_ACCEPTED
        if gated is not None:
            cap_id, method, args = gated["forward"]
            if (cap_id, method) != (req["cap"], req["method"]):
                decl = next((d for d in rec.caps if d["id"] == cap_id), None)
                if decl is None or method not in decl["methods"]:
                    return fail("no_such_method: 檢查點改送的 %s.%s 節點沒宣告" % (cap_id, method))
                try:
                    args = self.ck.fields(self.c["capabilities"][decl["kind"]]["methods"][method]["args"], args, "args")
                except ValueError as e:
                    return fail("bad_args: %s" % e)
                if (self._owner_decision(decl["kind"], method) or self.policy.replaces(rec.name, decl["kind"], method, args)) and (
                        bad := self._call_error(ep, req, decl["kind"], method, args, rec.name)) is not None:
                    return fail(bad)                                # a gate cannot turn an ordinary call into a decision of the owner
                req = {**req, "cap": cap_id, "method": method}
                base = {**base, "cap": cap_id, "method": method}
        sent, drawn = args, {}
        if decl["kind"] == "display.scene" and req["method"] == "show" and self._draws_for(ep, req):
            try:
                sent, drawn = self._host_render(decl["spec"], args)
            except hostrender.HostRenderError as e:                     # the answer a screen gives to a picture it refuses, given before anything is sent
                res = {"ok": False, "error": e.reason()}
                self.trace.emit("rpc_request", status="refused", args=args, **base)
                self.trace.emit("rpc_reply", node_id=rec.node_id, caller=ep.name, target=rec.name, cap=req["cap"], method=req["method"], rpc=req["id"],
                                hub_rpc=None, ok=True, result=res, error=None)
                self._send_reply(ep, req["id"], self.hub_id, True, res)
                return M.ACK_ACCEPTED
        args, wash = self._night_wash(rec, decl, req["method"], args)
        if "refresh" in args:
            sent = dict(sent, refresh=args["refresh"])
        self._rpc_seq += 1
        hid = self._rpc_seq
        fwd = cbor.dumps({"id": hid, "to": rec.node_id, "cap": req["cap"], "method": req["method"], "args": sent})
        if rec.ep.max_payload is not None and len(fwd) > rec.ep.max_payload:      # it may have grown here: the bytes of a blob, a picture drawn for the screen
            return fail(too_large(len(fwd), rec.ep.max_payload))
        loop = asyncio.get_event_loop()
        timeout = self.rpc_timeout_for(rec, decl["kind"])
        timer = loop.call_later(timeout, self._rpc_timeout, hid, timeout)
        self.pending[hid] = Pending(ep, req["id"], rec.node_id, req["cap"], decl["kind"], req["method"], timer, wash=wash)
        self.rpc_last[rec.node_id] = self.clock()
        self.trace.emit("rpc_request", status="forwarded", args=args, hub_rpc=hid, **base, **drawn, **({"night_wash": True} if wash else {}))
        rec.ep.send_deliver(rec.ep.alloc_id(), ep.node_id, self.T["rpc_request"], fwd)
        return M.ACK_ACCEPTED

    def _owner_decision(self, kind, method):
        return self.c["capabilities"][kind]["methods"][method].get("owner_decision") is True

    def _call_error(self, ep, req, kind, method, args, target):
        """May this caller call this method of a node? None, or the error of the reply."""
        cat, owner = self.c["capabilities"][kind]["permission"], self._owner_decision(kind, method)
        replaces = self.policy.replaces(target, kind, method, args)
        if req.get("app") is not None and self.devbind is not None:     # an app on a device: the class's mode, then the owner's answer for this app (both in hub/devbind.py)
            return self.devbind.check(ep, req["app"], cat, kind, method, owner_decision=owner, replaces=replaces)
        return self.permission_error(ep, cat, kind, method, target, owner_decision=owner, replaces=replaces, quiet=owner and req["to"] == ep.node_id)      # quiet: a provider asks whether this Hub holds its method back

    @staticmethod
    def _draws_for(ep, req):
        """Apps (on the Hub or on a device) do not know which screens draw only images: the Hub draws for them. A tool on its own connection sends what it means to send."""
        return req.get("app") is not None or not isinstance(ep, ConnEndpoint)

    @staticmethod
    def _host_render(spec, args):
        """(the args to send, the note for the trace) for a scene to a screen with this declared spec; the args as they are when the device draws them itself."""
        if not hostrender.image_only(spec) or hostrender.draws_itself(spec, args["scene"]):
            return args, {}
        scene, _ = hostrender.to_images(spec, args["scene"])
        return dict(args, scene=scene), {"host_render": {"bytes": sum(len(e["bits"]) for e in scene["elements"])}}

    def rpc_timeout_for(self, rec, kind):
        """對節點 rec 的 kind 能力的請求，Hub 等多久：能力種類自己的值（rpc_timeouts）或預設；會睡的慢面板再提高到不低於 SLOW_PANEL_RPC_TIMEOUT。"""
        t = self.rpc_timeouts.get(kind, self.rpc_timeout)
        if self.has_slow_sleepy_panel(rec):
            t = max(t, self.slow_panel_rpc_timeout)
        return t

    @staticmethod
    def has_slow_sleepy_panel(rec):
        return any(d["kind"] == "display.scene" and d["spec"].get("refresh") == "slow" and d["spec"].get("sleepy") for d in rec.caps)

    def _night_wash(self, rec, decl, method, args):
        """夜間整頁洗白（hub/nightwash.py）：對宣告了 ghost_hard 的螢幕，時段內每天第一則沒指定 refresh 的 show 改成 refresh=full。
        回傳 (要轉送的 args, 回覆成功時要記下的節點名稱或 None)。app 自己在時段內送 full 也算洗過（不重複洗）。"""
        nw = self.night_wash
        if nw is None or decl["kind"] != "display.scene" or method != "show" or not nightwash.declares_partial(decl["spec"]):
            return args, None
        want = args.get("refresh")
        if want == "full":
            return args, (rec.name if nw.in_window() else None)
        if want not in (None, "auto") or not nw.due(rec.name):
            return args, None
        return dict(args, refresh="full"), rec.name

    def _gate_rpc(self, ep, rec, decl, method, args):
        """跑 rpc_gates（第一個有意見的算數）。檢查點壞掉不能讓請求消失：記一筆 trace，照常送。"""
        for g in self.rpc_gates:
            try:
                out = g(ep, rec, decl, method, args)
            except Exception as e:  # noqa: BLE001
                self.trace.emit("rpc_gate_error", caller=ep.name, target=rec.name, cap=decl["id"], method=method,
                                msg="%s: %s" % (type(e).__name__, e))
                continue
            if out is not None:
                return out
        return None

    def _rpc_timeout(self, hid, seconds):
        if hid in self.pending:
            self._over(hid, self.pending[hid])
            self._finish_pending(hid, ok=False, error="timeout: " + NO_ANSWER % seconds)

    def _over(self, hid, p):
        """This call ended without the device's answer. If the answer still comes, it is late and not wrong (_rpc_reply)."""
        self._ended[hid] = p
        while len(self._ended) > ENDED_KEPT:
            del self._ended[next(iter(self._ended))]

    def _finish_pending(self, hid, ok, result=None, error=None):
        p = self.pending.pop(hid, None)
        if p is None:
            return
        p.timer.cancel()
        self.rpc_last[p.target_id] = self.rpc_done[p.caller.node_id] = self.clock()
        self.trace.emit("rpc_reply", node_id=p.target_id, caller=p.caller.name,
                        target=self._name_of(p.target_id), cap=p.cap, method=p.method, rpc=p.caller_rpc,
                        hub_rpc=hid, ok=ok, result=result if ok else None, error=error)
        self._send_reply(p.caller, p.caller_rpc, p.target_id, ok, result, error)

    def _rpc_reply(self, ep, payload):
        try:
            rep = self.ck.check("RpcReply", cbor.loads(payload))
        except (cbor.CborError, ValueError) as e:
            self.trace.emit("rpc_rejected", node_id=ep.node_id, name=ep.name, reason="回覆不合契約：%s" % e)
            return M.ACK_REJECTED
        p = self.pending.get(rep["id"])
        late = self._ended.get(rep["id"]) if p is None else None
        if late is not None and late.target_id == ep.node_id:
            del self._ended[rep["id"]]
            self.trace.emit("rpc_late", node_id=ep.node_id, caller=late.caller.name, target=ep.name, cap=late.cap, method=late.method, rpc=late.caller_rpc, hub_rpc=rep["id"])
            return M.ACK_REJECTED                      # as before: the device learns that nobody took it
        if p is None or p.target_id != ep.node_id:
            self.trace.emit("rpc_rejected", node_id=ep.node_id, name=ep.name, reason="沒有人在等這個回覆（或不是你的）")
            return M.ACK_REJECTED
        if not rep["ok"]:
            self._finish_pending(rep["id"], False, error=rep.get("error") or "unknown_error")
            return M.ACK_ACCEPTED
        mdef = self.c["capabilities"][p.kind]["methods"][p.method]
        try:
            result = self._peer_ck(ep).fields(mdef["result"], rep.get("result") or {}, "result")
        except ValueError as e:
            self._finish_pending(rep["id"], False, error="bad_result: 節點回的結果不合契約：%s" % e)
            return M.ACK_ACCEPTED
        if p.wash and result.get("ok") is not False and self.night_wash is not None:
            self.night_wash.done(p.wash)               # 節點收下了整頁刷新：今天洗過了（失敗就留到下一次 show 再試）
        self._finish_pending(rep["id"], True, result=result)
        return M.ACK_ACCEPTED
