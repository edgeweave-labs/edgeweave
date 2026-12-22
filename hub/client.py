"""連到 Hub 的客戶端：假節點、CLI 工具都用它。走和真節點一樣的路（TCP＋stream binding＋BorrowLink session）。"""
import asyncio
import secrets

import contract
from contract import cbor
from hub import ids, msg
from link import message as M
from link import session

RPC_TIMEOUT = 10.0


class RpcError(Exception):
    pass


class TooLarge(RpcError):
    """The request, or what the other side has to answer, does not fit into one message. Asking again gives the same."""


class Client:
    def __init__(self, name, board, caps=None, token="", node_id=None, boot_id=None, key=None):
        """key：這個節點的 HMAC 金鑰（連區網監聽用）。有 key 就做挑戰—回應認證，宣告裡不放 token。"""
        self.c = contract.load()
        self.T = self.c["topics"]
        self.name, self.board, self.caps = name, board, caps or []
        self.token = token
        self.key = key
        self.node_id = node_id or ids.node_id_for(name)
        self.boot_id = boot_id or secrets.token_hex(8)       # 每次啟動都不同
        self.sess = None
        self.hub_id = None
        self.directory = None
        self._ids = 0
        self._acks = {}
        self._rpcs = {}
        self._subs = {}                  # (source, topic) -> callback(value_bytes)
        self._reader = None
        self.rpc_handler = None          # async fn(source_id, req) -> result dict；丟 RpcError 表示失敗
        self.closed = asyncio.Event()
        self.dir_event = asyncio.Event()
        self.on_directory = None         # 目錄有變動時呼叫（同步、要很快；不能在裡面 await 這個 client 的訂閱或 RPC：收訊息的迴圈正是它自己）

    # ------------------------------------------------------------ 連線

    async def connect(self, host, port, timeout=5.0):
        reader, writer = await asyncio.open_connection(host, port)
        self.sess = await session.initiate(reader, writer, self.node_id)
        self.hub_id = self.sess.peer_node_id
        if self.key is not None:
            from hub import auth as hub_auth
            await hub_auth.client_handshake(self, timeout)
        manifest = {"auth": "" if self.key is not None else self.token, "name": self.name, "node_id": self.node_id, "boot_id": self.boot_id,
                    "board": self.board, "caps": self.caps}
        if self.c["version"] > 0:                       # like the firmware: version 0 declares nothing (contract evolution rule)
            manifest["contract_version"] = self.c["version"]
        mid = self._next()
        fut = asyncio.get_running_loop().create_future()
        self._acks[mid] = fut
        await self.sess.send_message(M.encode_publish(mid, self.T["manifest"], cbor.dumps(manifest)))
        self._reader = asyncio.ensure_future(self._read_loop())
        try:
            status = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            await self.close()
            raise ConnectionError(msg.M("client.no_answer")) from None
        if status != M.ACK_ACCEPTED:
            await self.close()
            raise ConnectionError(msg.M("client.announce_refused", why=M.ACK_NAMES[status]))
        return self

    async def close(self):
        if self._reader:
            self._reader.cancel()
        if self.sess:
            await self.sess.close()
        self.closed.set()

    async def _send(self, payload):
        """Send one message. A session that has ended is a ConnectionError, like every other way a connection can be gone."""
        try:
            await self.sess.send_message(payload)
        except (session.LinkClosed, session.LinkReset) as e:
            raise ConnectionError(msg.M("client.closed")) from e

    def _next(self):
        self._ids = (self._ids % 0xFFFF) + 1
        return self._ids

    async def _read_loop(self):
        try:
            while True:
                try:
                    raw = await self.sess.recv_message()
                except (session.LinkClosed, session.LinkReset):
                    break
                cmd = M.decode(raw)
                if cmd["cmd"] == "ACK":
                    f = self._acks.pop(cmd["request_id"], None)
                    if f and not f.done():
                        f.set_result(cmd["status"])
                elif cmd["cmd"] == "DELIVER":
                    await self.sess.send_message(M.encode_ack(cmd["message_id"], M.ACK_ACCEPTED))
                    if cmd["topic"] == self.T["rpc_request"]:
                        asyncio.ensure_future(self._on_deliver(cmd))     # RPC 可能要等一下，不擋住其他訊息
                    else:
                        await self._on_deliver(cmd)                      # 數據點要保持順序
        except asyncio.CancelledError:
            pass
        finally:
            self.closed.set()
            for f in list(self._acks.values()) + list(self._rpcs.values()):
                if not f.done():
                    f.set_exception(ConnectionError(msg.M("client.closed")))
                    f.exception()               # the one waiting may be gone already: do not leave a "never retrieved" warning

    async def _on_deliver(self, cmd):
        topic, src = cmd["topic"], cmd["source_node_id"]
        if topic == self.T["rpc_request"]:
            await self._serve_rpc(src, cmd["payload"])
        elif topic == self.T["rpc_reply"]:
            rep = cbor.loads(cmd["payload"])
            f = self._rpcs.pop(rep["id"], None)
            if f and not f.done():
                f.set_result(rep)
        elif topic == self.T["directory"] and src == self.hub_id:
            self.directory = cbor.loads(cmd["payload"])
            self.dir_event.set()
            if self.on_directory is not None:
                self.on_directory(self.directory)
        else:
            cb = self._subs.get((src, topic))
            if cb:
                r = cb(cbor.loads(cmd["payload"]))
                if asyncio.iscoroutine(r):
                    await r

    async def _serve_rpc(self, source_id, payload):
        req = cbor.loads(payload)
        try:
            if self.rpc_handler is None:
                raise RpcError("no_handler: 這個節點不處理 RPC")
            result = self.rpc_handler(source_id, req)
            if asyncio.iscoroutine(result):
                result = await result
            rep = {"id": req["id"], "ok": True, "result": result}
        except RpcError as e:
            rep = {"id": req["id"], "ok": False, "error": str(e)}
        except Exception as e:  # noqa: BLE001
            rep = {"id": req["id"], "ok": False, "error": "internal: %s: %s" % (type(e).__name__, e)}
        try:
            try:
                await self.publish(self.T["rpc_reply"], cbor.dumps(rep), wait=False)
            except session.MessageTooLarge as e:
                await self.publish(self.T["rpc_reply"], cbor.dumps({"id": req["id"], "ok": False, "error": msg.too_large(e.size, e.limit)}), wait=False)
        except ConnectionError:
            pass                                # the caller's connection ended while we worked: nobody is waiting for the reply

    # ------------------------------------------------------------ 發布／訂閱／RPC

    async def publish(self, topic, payload, wait=True, timeout=5.0):
        mid = self._next()
        fut = None
        if wait:
            fut = asyncio.get_running_loop().create_future()
            self._acks[mid] = fut
        try:
            await self._send(M.encode_publish(mid, topic, payload))
        except BaseException:
            self._acks.pop(mid, None)
            raise
        if fut:
            try:
                return await asyncio.wait_for(fut, timeout)
            except BaseException:       # 逾時或被取消：等待表裡不留沒人接的 future
                self._acks.pop(mid, None)
                raise
        return None

    async def subscribe(self, source_id, topic, callback=None, lease=0, policy=M.QUEUE_LATEST, timeout=5.0):
        rid = self._next()
        fut = asyncio.get_running_loop().create_future()
        self._acks[rid] = fut
        if callback:
            self._subs[(source_id, topic)] = callback
        try:
            await self._send(M.encode_subscribe(rid, source_id, topic, lease, policy))
            return await asyncio.wait_for(fut, timeout)
        except BaseException:
            self._acks.pop(rid, None)
            raise

    async def subscribe_directory(self, timeout=5.0):
        """The Hub sends the directory now and at every change (`directory`, `dir_event`, `on_directory`)."""
        st = await self.subscribe(self.hub_id, self.T["directory"], None, 0, M.QUEUE_LATEST, timeout)
        if st != M.ACK_ACCEPTED:
            raise ConnectionError(msg.M("client.no_directory", why=M.ACK_NAMES[st]))

    async def watch_directory(self, timeout=5.0):
        await self.subscribe_directory(timeout)
        await asyncio.wait_for(self.dir_event.wait(), timeout)
        return self.directory

    async def rpc(self, to_id, cap, method, args=None, timeout=RPC_TIMEOUT):
        rid = self._next()
        fut = asyncio.get_running_loop().create_future()
        self._rpcs[rid] = fut
        req = {"id": rid, "to": to_id, "cap": cap, "method": method, "args": args or {}}
        try:
            st = await self.publish(self.T["rpc_request"], cbor.dumps(req), timeout=timeout)
            if st != M.ACK_ACCEPTED:
                raise RpcError(msg.M("client.refused", why=M.ACK_NAMES[st]))
            rep = await asyncio.wait_for(fut, timeout)
        except session.MessageTooLarge as e:
            raise TooLarge(msg.too_large(e.size, e.limit)) from None
        finally:                        # 沒送出、逾時或被取消：不要把等不到的 future 留在表裡（長時間執行的工作台會一直累積）
            self._rpcs.pop(rid, None)
        if not rep["ok"]:
            why = rep.get("error", "unknown")
            raise TooLarge(why) if why.startswith(msg.TOO_LARGE) else RpcError(why)
        return rep.get("result")

    def find_node(self, ref):
        for n in (self.directory or {}).get("nodes", []):
            if ref in (n["name"], n["node_id"]) or ref == "0x%016x" % n["node_id"]:
                return n
        return None
