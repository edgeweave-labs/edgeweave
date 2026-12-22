"""假的 Home Assistant：本機一個 asyncio 伺服器，同一個埠說 REST 與 WebSocket（/api/websocket）。測試一律打它，不碰真的 HA。

只做測試要的部分：
- REST：GET /api/states、GET /api/states/<id>、POST /api/states/<id>、POST /api/events/<type>、POST /api/services/<domain>/<service>。
  都要 Authorization: Bearer <token>，否則 401。每個請求記進 requests（method、path、body、token 對不對）。
  預報：POST /api/services/weather/get_forecasts?return_response（和真的 HA 一樣要帶 return_response，回 {changed_states, service_response: {實體: {forecast}}}）；
  資料放在 forecasts（實體 → 每日預報清單）；沒有的實體回 400。
- WebSocket：auth_required → auth → auth_ok／auth_invalid → subscribe_events（state_changed）→ result；ping → pong；push_change() 推 state_changed。
- 故障注入：redirect_to（GET 回 302）、leak_token_in_errors（錯誤回應的內容塞進 token，驗證提供者不會把回應內容傳出去）、
  down（一接上就關）、drop_ws()（切斷所有 WebSocket，測重連）、slow（GET 先睡幾秒）。
"""
import asyncio
import json
from datetime import datetime, timezone

from hostnode import wsclient

TOKEN = "fake-ha-token-0123456789"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class FakeHa:
    def __init__(self, token=TOKEN, states=None):
        self.token = token
        self.states = {}
        for eid, (state, attrs) in (states or {}).items():
            self.states[eid] = {"entity_id": eid, "state": state, "attributes": dict(attrs), "last_changed": now_iso()}
        self.requests = []
        self.posted_states = {}              # entity_id -> body（POST /api/states）
        self.events = []                     # (event_type, body)
        self.services = []                   # (domain, service, body)
        self.forecasts = {}                  # entity_id -> 每日預報清單（HA 的格式）
        self.forecast_calls = []             # get_forecasts 收到的 body
        self.known_services = {"light": {"turn_on", "turn_off", "toggle"}, "fan": {"turn_on", "turn_off"}, "homeassistant": {"turn_on", "turn_off"}}
        self.redirect_to = None
        self.leak_token_in_errors = False
        self.down = False
        self.slow = 0.0
        self.ws_clients = []                 # 已訂閱的 WebSocket writer
        self.ws_connects = 0
        self.ws_auth_ok = True
        self.server = None
        self.port = None
        self._conns = set()

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.port

    async def start(self):
        self.server = await asyncio.start_server(self._on_conn, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        await self.drop_ws()
        self.server.close()
        await self.server.wait_closed()

    def set_state(self, eid, state, attrs=None):
        self.states[eid] = {"entity_id": eid, "state": state, "attributes": dict(attrs or self.states.get(eid, {}).get("attributes", {})),
                            "last_changed": now_iso()}

    async def push_change(self, eid, state, attrs=None):
        old = self.states.get(eid)
        self.set_state(eid, state, attrs)
        await self._broadcast({"id": 1, "type": "event", "event": {"event_type": "state_changed", "data": {
            "entity_id": eid, "old_state": old, "new_state": self.states[eid]}}})

    async def _broadcast(self, msg):
        for w in list(self.ws_clients):
            try:
                w.write(wsclient.encode_frame(wsclient.OP_TEXT, json.dumps(msg), mask=False))
                await w.drain()
            except (OSError, ConnectionError):
                self.ws_clients.remove(w)

    async def drop_ws(self):
        for w in list(self.ws_clients):
            try:
                w.close()
            except OSError:
                pass
        self.ws_clients.clear()
        for w in list(self._conns):
            try:
                w.close()
            except OSError:
                pass

    # ---------------------------------------------------------------- 連線

    async def _on_conn(self, reader, writer):
        self._conns.add(writer)
        try:
            if self.down:
                return
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = await reader.read(4096)
                if not chunk:
                    return
                head += chunk
            head, _, rest = head.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            hdr = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
            if hdr.get("upgrade", "").lower() == "websocket" and path == "/api/websocket":
                await self._ws(reader, writer, hdr, rest)
                return
            n = int(hdr.get("content-length", "0"))
            body = rest
            while len(body) < n:
                body += await reader.read(n - len(body))
            await self._rest(writer, method, path, hdr, body)
        except (OSError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._conns.discard(writer)
            try:
                writer.close()
            except OSError:
                pass

    # ---------------------------------------------------------------- REST

    async def _reply(self, w, status, data=None, location=None):
        raw = b"" if data is None else json.dumps(data).encode()
        lines = ["HTTP/1.1 %d X" % status, "Content-Type: application/json", "Content-Length: %d" % len(raw), "Connection: close"]
        if location:
            lines.append("Location: " + location)
        w.write(("\r\n".join(lines) + "\r\n\r\n").encode() + raw)
        await w.drain()

    async def _rest(self, w, method, path, hdr, body):
        auth_ok = hdr.get("authorization") == "Bearer " + self.token
        try:
            parsed = json.loads(body) if body else None
        except ValueError:
            parsed = "<bad json>"
        self.requests.append({"method": method, "path": path, "body": parsed, "auth_ok": auth_ok})
        if self.slow:
            await asyncio.sleep(self.slow)
        if not auth_ok:
            await self._reply(w, 401, {"message": "401: Unauthorized " + (self.token if self.leak_token_in_errors else "")})
            return
        if self.redirect_to and method == "GET":
            await self._reply(w, 302, None, location=self.redirect_to)
            return
        if method == "GET" and path == "/api/states":
            await self._reply(w, 200, list(self.states.values()))
        elif method == "GET" and path.startswith("/api/states/"):
            st = self.states.get(path[len("/api/states/"):])
            if st is None:
                await self._reply(w, 404, {"message": "Entity not found. " + (self.token if self.leak_token_in_errors else "")})
            else:
                await self._reply(w, 200, st)
        elif method == "POST" and path.startswith("/api/states/"):
            eid = path[len("/api/states/"):]
            new = eid not in self.states
            self.posted_states[eid] = parsed
            self.states[eid] = {"entity_id": eid, "state": parsed["state"], "attributes": parsed.get("attributes", {}), "last_changed": now_iso()}
            await self._reply(w, 201 if new else 200, self.states[eid])
        elif method == "POST" and path.startswith("/api/events/"):
            self.events.append((path[len("/api/events/"):], parsed))
            await self._reply(w, 200, {"message": "Event fired."})
        elif method == "POST" and path.split("?", 1)[0] == "/api/services/weather/get_forecasts":
            self.forecast_calls.append(parsed)
            eid = parsed.get("entity_id") if isinstance(parsed, dict) else None
            if "return_response" not in path or eid not in self.forecasts:
                await self._reply(w, 400, {"message": "Entity not found. " + (self.token if self.leak_token_in_errors else "")})
            else:
                await self._reply(w, 200, {"changed_states": [], "service_response": {eid: {"forecast": self.forecasts[eid]}}})
        elif method == "POST" and path.startswith("/api/services/"):
            parts = path[len("/api/services/"):].split("/")
            d, s = parts[0], parts[1] if len(parts) > 1 else ""
            self.services.append((d, s, parsed))
            if s not in self.known_services.get(d, ()):
                await self._reply(w, 404, {"message": "Service not found. " + (self.token if self.leak_token_in_errors else "")})
            elif isinstance(parsed, dict) and parsed.get("bad"):
                await self._reply(w, 400, {"message": "bad data"})
            else:
                eid = parsed.get("entity_id") if isinstance(parsed, dict) else None
                if eid in self.states and s in ("turn_on", "turn_off"):
                    await self.push_change(eid, s[5:])
                await self._reply(w, 200, [])
        else:
            await self._reply(w, 404, {"message": "no route"})

    # ---------------------------------------------------------------- WebSocket

    async def _send(self, w, msg):
        w.write(wsclient.encode_frame(wsclient.OP_TEXT, json.dumps(msg), mask=False))
        await w.drain()

    async def _ws(self, reader, writer, hdr, rest):
        key = hdr["sec-websocket-key"]
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Accept: %s\r\n\r\n" % wsclient.accept_key(key)).encode())
        await writer.drain()
        self.ws_connects += 1
        buf = bytearray(rest)

        async def recv():
            while True:
                fr = wsclient.decode_frame(buf)
                if fr is not None:
                    _, op, payload, used = fr
                    del buf[:used]
                    if op == wsclient.OP_CLOSE:
                        raise ConnectionError
                    if op == wsclient.OP_TEXT:
                        return json.loads(payload)
                    continue
                chunk = await reader.read(4096)
                if not chunk:
                    raise ConnectionError
                buf.extend(chunk)
        try:
            await self._send(writer, {"type": "auth_required", "ha_version": "2099.1.0"})
            msg = await recv()
            if not self.ws_auth_ok or msg.get("type") != "auth" or msg.get("access_token") != self.token:
                await self._send(writer, {"type": "auth_invalid", "message": "Invalid access token"})
                return
            await self._send(writer, {"type": "auth_ok", "ha_version": "2099.1.0"})
            while True:
                msg = await recv()
                if msg.get("type") == "subscribe_events":
                    self.ws_clients.append(writer)
                    await self._send(writer, {"id": msg["id"], "type": "result", "success": True, "result": None})
                elif msg.get("type") == "ping":
                    await self._send(writer, {"id": msg["id"], "type": "pong"})
        except (OSError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            if writer in self.ws_clients:
                self.ws_clients.remove(writer)
