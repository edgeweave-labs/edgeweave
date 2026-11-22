"""最小的 WebSocket 客戶端（RFC 6455）。只用標準函式庫（這台沒有 websockets 套件）。

分兩層：
- 純函式：accept_key、encode_frame、decode_frame（frame 的位元組只在這裡定義；測試用 RFC 6455 的範例逐位元組對）。
- WsClient：asyncio 連線（ws／wss）、握手、收發文字訊息、自動回 ping、處理分片與 close。

不做的事：壓縮擴充、子協定、自動重連（重連由上層決定）。收到超過 MAX_MESSAGE 的訊息就斷線（不吞進記憶體）。
這一層不認得任何憑證：標頭由呼叫端給，錯誤訊息只帶固定的白話，不帶標頭內容。
"""
import asyncio
import base64
import hashlib
import os
import ssl
import struct
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
MAX_MESSAGE = 4 * 1024 * 1024
MAX_HEADER = 16 * 1024


class WsError(Exception):
    pass


class WsClosed(WsError):
    pass


def accept_key(key_b64):
    """握手：伺服器回的 Sec-WebSocket-Accept。"""
    return base64.b64encode(hashlib.sha1((key_b64 + GUID).encode("ascii")).digest()).decode("ascii")


def encode_frame(opcode, payload=b"", mask=True, fin=True, mask_key=None):
    """編一個 frame。客戶端送出的一定要遮罩（mask=True）；伺服器送出的不遮罩（測試用的假伺服器用 mask=False）。"""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    n = len(payload)
    out = bytearray([(0x80 if fin else 0) | opcode])
    flag = 0x80 if mask else 0
    if n < 126:
        out.append(flag | n)
    elif n < 65536:
        out.append(flag | 126)
        out += struct.pack(">H", n)
    else:
        out.append(flag | 127)
        out += struct.pack(">Q", n)
    if mask:
        key = mask_key if mask_key is not None else os.urandom(4)
        out += key
        out += bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    else:
        out += payload
    return bytes(out)


def decode_frame(buf, max_payload=MAX_MESSAGE):
    """從 buf 開頭解一個 frame。資料不夠回 None；夠了回 (fin, opcode, payload, 用掉幾個 byte)。壞的 frame 丟 WsError。"""
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    if b0 & 0x70:
        raise WsError("frame 帶了不認得的保留位元")
    fin, opcode = bool(b0 & 0x80), b0 & 0x0F
    masked, n, pos = bool(b1 & 0x80), b1 & 0x7F, 2
    if n == 126:
        if len(buf) < pos + 2:
            return None
        n, pos = struct.unpack(">H", buf[pos:pos + 2])[0], pos + 2
    elif n == 127:
        if len(buf) < pos + 8:
            return None
        n, pos = struct.unpack(">Q", buf[pos:pos + 8])[0], pos + 8
    if n > max_payload:
        raise WsError("訊息太大（%d bytes）" % n)
    if opcode >= 0x8 and (n > 125 or not fin):
        raise WsError("控制 frame 不合規")
    key = None
    if masked:
        if len(buf) < pos + 4:
            return None
        key, pos = buf[pos:pos + 4], pos + 4
    if len(buf) < pos + n:
        return None
    payload = bytes(buf[pos:pos + n])
    if key:
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload, pos + n


def parse_url(url):
    """ws://host:port/path 或 wss://…（也收 http／https，換成對應的 ws）。回傳 (tls, host, port, path)。"""
    u = urlsplit(url)
    scheme = {"ws": False, "wss": True, "http": False, "https": True}.get(u.scheme)
    if scheme is None or not u.hostname:
        raise WsError("網址要是 ws／wss／http／https 開頭")
    port = u.port or (443 if scheme else 80)
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    return scheme, u.hostname, port, path


class WsClient:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self._buf = bytearray()
        self._frag = None            # 分片訊息：[opcode, bytearray]
        self.closed = False

    @classmethod
    async def connect(cls, url, headers=None, ssl_context=None, timeout=10.0):
        tls, host, port, path = parse_url(url)
        if tls and ssl_context is None:
            ssl_context = ssl.create_default_context()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=ssl_context if tls else None, server_hostname=host if tls else None), timeout)
        except asyncio.TimeoutError:
            raise WsError("連線逾時") from None
        except (OSError, ssl.SSLError) as e:
            raise WsError("連不上（%s）" % type(e).__name__) from None
        ws = cls(reader, writer)
        try:
            await asyncio.wait_for(ws._handshake(host, port, path, headers or {}), timeout)
        except asyncio.TimeoutError:
            await ws.close()
            raise WsError("握手逾時") from None
        except BaseException:
            await ws.close()
            raise
        return ws

    async def _handshake(self, host, port, path, headers):
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        lines = ["GET %s HTTP/1.1" % path, "Host: %s:%d" % (host, port), "Upgrade: websocket", "Connection: Upgrade",
                 "Sec-WebSocket-Key: %s" % key, "Sec-WebSocket-Version: 13"]
        lines += ["%s: %s" % kv for kv in headers.items()]
        self.writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        await self.writer.drain()
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = await self.reader.read(4096)
            if not chunk:
                raise WsError("握手時對方關閉了連線")
            raw += chunk
            if len(raw) > MAX_HEADER:
                raise WsError("握手回應太長")
        head, _, rest = raw.partition(b"\r\n\r\n")
        text = head.decode("latin-1").split("\r\n")
        parts = text[0].split(" ", 2)
        if len(parts) < 2 or parts[1] != "101":
            raise WsError("伺服器沒有升級成 WebSocket（狀態 %s）" % (parts[1] if len(parts) > 1 else "?"))
        got = {}
        for ln in text[1:]:
            k, _, v = ln.partition(":")
            got[k.strip().lower()] = v.strip()
        if got.get("sec-websocket-accept") != accept_key(key):
            raise WsError("握手的 Sec-WebSocket-Accept 對不上")
        self._buf += rest

    async def send_text(self, text):
        await self._send(OP_TEXT, text)

    async def _send(self, opcode, payload):
        if self.closed:
            raise WsClosed("連線已關閉")
        try:
            self.writer.write(encode_frame(opcode, payload, mask=True))
            await self.writer.drain()
        except (OSError, ConnectionError) as e:
            self.closed = True
            raise WsClosed("送出時連線斷了（%s）" % type(e).__name__) from None

    async def recv(self):
        """收下一則完整訊息（text 回 str、binary 回 bytes）。自動回 ping；收到 close 丟 WsClosed。"""
        while True:
            fr = decode_frame(self._buf)
            if fr is None:
                try:
                    chunk = await self.reader.read(65536)
                except (OSError, ConnectionError):
                    chunk = b""
                if not chunk:
                    self.closed = True
                    raise WsClosed("對方關閉了連線")
                self._buf += chunk
                continue
            fin, op, payload, used = fr
            del self._buf[:used]
            if op == OP_PING:
                await self._send(OP_PONG, payload)
            elif op == OP_PONG:
                continue
            elif op == OP_CLOSE:
                try:
                    await self._send(OP_CLOSE, payload[:2])
                except WsClosed:
                    pass
                self.closed = True
                raise WsClosed("對方要求關閉")
            elif op in (OP_TEXT, OP_BINARY):
                if self._frag is not None:
                    raise WsError("上一則分片還沒結束")
                if fin:
                    return self._message(op, payload)
                self._frag = [op, bytearray(payload)]
            elif op == OP_CONT:
                if self._frag is None:
                    raise WsError("沒有開頭的分片")
                self._frag[1] += payload
                if len(self._frag[1]) > MAX_MESSAGE:
                    raise WsError("訊息太大")
                if fin:
                    op0, data = self._frag
                    self._frag = None
                    return self._message(op0, bytes(data))
            else:
                raise WsError("不認得的 opcode %d" % op)

    @staticmethod
    def _message(op, payload):
        if op == OP_TEXT:
            try:
                return payload.decode("utf-8")
            except UnicodeDecodeError:
                raise WsError("文字訊息不是合法的 UTF-8") from None
        return payload

    async def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.writer.write(encode_frame(OP_CLOSE, struct.pack(">H", 1000), mask=True))
                await self.writer.drain()
            except (OSError, ConnectionError, RuntimeError):
                pass
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except (OSError, ConnectionError, ssl.SSLError):
            pass
