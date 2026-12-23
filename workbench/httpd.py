"""很小的 asyncio HTTP 伺服器：路由、JSON、靜態檔、Server-Sent Events。只用標準函式庫。

安全：
- 預設只聽 127.0.0.1（由呼叫端決定）；不做登入，所以另外擋兩件事：
  1. Host 標頭必須是 IP 位址、localhost，或明確允許的名稱（擋 DNS rebinding：別人的網頁把網域指到 127.0.0.1）。
  2. 會改東西的請求（POST）必須帶自訂標頭 X-Weave-Wb，而且 Origin（如果有）要和 Host 一致（擋跨站請求）。
- A program that embeds the workbench may pass `front`: `async front(req, answer)` gets every request that passed the two checks (pages, API, event streams)
  and returns the Response or Stream; `await answer(req)` is what the workbench itself says. Without a front nothing is different.
- A process that holds something back (plugins/offers.py) answers only the routes whose kind it offers (workbench/routes.py); the others are addresses that do not exist.
"""
import asyncio
import ipaddress
import json
import logging
import math
import mimetypes
import re
import secrets
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import i18n
from hub import msg
from plugins import offers
from workbench import routes

MAX_HEADER = 16 * 1024
MAX_BODY = 2 * 1024 * 1024
UPLOAD_BODY = 24 * 1024 * 1024                 # documents given to the AI (base64 in JSON): only on these paths
UPLOAD_PATHS = ("/api/models/generate",)
WB_HEADER = "x-weave-wb"
MAX_DEPTH = 100                                # lists and tables in each other in a body: more than any request has, less than what a function that walks them can take
INT_MIN, INT_MAX = -(1 << 63), (1 << 64) - 1   # what a message to a device can carry (hub/msg.py packs them)
log = logging.getLogger("edgeweave.workbench")


class HttpError(Exception):
    """`message` is a catalog key (i18n/*/srv.json) with `params`, or plain text (shown as it is); the server writes it in the language of the request."""

    def __init__(self, status, message, **params):
        super().__init__(message)
        self.status, self.message, self.params = status, message, params


class Request:
    def __init__(self, method, path, query, headers, body):
        self.method, self.path, self.query, self.headers, self.body = method, path, query, headers, body
        # language: ?lang= (the page's choice), X-Weave-Lang, Accept-Language, English
        chosen = (query.get("lang") or [None])[0] or headers.get("x-weave-lang")
        self.lang = i18n.normalize(chosen) or i18n.pick(headers.get("accept-language"))

    def json(self):
        """The body: always a table, with only what a message can carry. No body is an empty table. Everything else is a mistake of the caller (400), said here once and not by whoever reads
        a field: a list or a word where a table belongs, Infinity and NaN (JSON has neither), a number too large, half a character, more levels than MAX_DEPTH."""
        try:
            v = json.loads(self.body.decode("utf-8") or "{}")
            if not isinstance(v, dict):
                raise ValueError("not a table")
            _carried(v)
        except (ValueError, RecursionError):                    # a UnicodeError is a ValueError
            raise HttpError(400, "srv.bad_json") from None
        return v

    def arg(self, name, default=None):
        v = self.query.get(name)
        return v[0] if v else default

    def number(self, name, default=0, least=0):
        """A whole number in the address, `least` or more."""
        v = self.arg(name)
        if v is None:
            return default
        if not re.fullmatch(r"[0-9]{1,15}", v) or int(v) < least:
            raise HttpError(400, "srv.bad_number", name=name)
        return int(v)


def _carried(v):
    todo = [(v, 1)]
    while todo:
        x, depth = todo.pop()
        if isinstance(x, str):
            x.encode("utf-8")                                   # half of a surrogate pair is no text
        elif isinstance(x, float):
            if not math.isfinite(x):
                raise ValueError("not a number")
        elif isinstance(x, int):
            if not INT_MIN <= x <= INT_MAX:
                raise ValueError("too large")
        elif isinstance(x, (dict, list)):
            if depth > MAX_DEPTH:
                raise ValueError("too deep")
            if isinstance(x, dict):
                todo += [(k, depth) for k in x]
                x = x.values()
            todo += [(y, depth + 1) for y in x]


class Response:
    def __init__(self, body=b"", status=200, ctype="application/octet-stream", headers=None):
        self.body, self.status, self.ctype, self.headers = body, status, ctype, headers or {}


def json_response(obj, status=200):
    return Response(json_bytes(obj), status, "application/json; charset=utf-8")


def json_bytes(obj):
    """The one writer of what a page reads. A device may send Infinity or NaN (its messages have them, JSON does not, and one of them makes the whole answer unreadable): null."""
    try:
        text = json.dumps(obj, ensure_ascii=False, default=_default, allow_nan=False)
    except ValueError:
        text = json.dumps(_finite(obj), ensure_ascii=False, default=_default, allow_nan=False)
    return text.encode("utf-8", "replace")


def _finite(v):
    if isinstance(v, dict):
        return {str(k) if isinstance(k, float) else k: _finite(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_finite(x) for x in v]
    return None if isinstance(v, float) and not math.isfinite(v) else v


def _default(o):
    if isinstance(o, (bytes, bytearray)):
        return {"bytes": len(o)}
    return str(o)


class Stream:
    """Server-Sent Events 的回應：路由回傳它，伺服器就一直開著連線，直到 close()。`headers`: more of them, as in a Response."""

    def __init__(self, lang=i18n.DEFAULT):
        self.q = asyncio.Queue(2000)
        self.closed = False
        self.headers = {}
        self.lang = lang                # the language of this browser tab: texts in events are written in it

    def send(self, obj, event=None):
        if self.closed:
            return
        try:
            self.q.put_nowait((event, obj))
        except asyncio.QueueFull:
            self.close()                 # 跟不上就斷線；瀏覽器會自己重連並重新取得完整狀態

    def close(self):
        self.closed = True
        try:
            self.q.put_nowait((None, None))
        except asyncio.QueueFull:
            pass


STATUS = {200: "OK", 204: "No Content", 303: "See Other", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
          405: "Method Not Allowed", 409: "Conflict", 411: "Length Required", 413: "Payload Too Large", 429: "Too Many Requests", 500: "Internal Server Error",
          503: "Service Unavailable"}


class Server:
    # Without vibe there is no "say one sentence" box: the home page asks /vibe.json first and only loads
    # vibe.js (and its stylesheet) when the backend says they are on, so the frontend never renders a button
    # that would answer 404. The backend never edits the page's text: the switch is data, not a search-and-replace.
    VIBE_SCRIPTS = ("/vibe.js",)
    VIBE_STYLES = ("/vibe.css",)
    VIBE_FILES = VIBE_SCRIPTS + VIBE_STYLES

    def __init__(self, host="127.0.0.1", port=0, allow_hosts=(), static_dir=None, front=None, vibe=True):
        self.host, self.port, self.front = host, port, front
        self.allow_hosts = {h.lower() for h in allow_hosts}
        self.static_dir = Path(static_dir) if static_dir else None
        self.vibe = vibe
        self.routes = []             # (method, regex, fn)
        self._server = None
        self._conns = set()
        self.streams = set()

    def route(self, method, pattern):
        rx = re.compile("^" + pattern + "$")

        def deco(fn):
            self.routes.append((method, rx, fn))
            return fn
        return deco

    async def start(self):
        self._server = await asyncio.start_server(self._conn, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self):
        if self._server:
            self._server.close()
        for s in list(self.streams):
            s.close()
        for t in list(self._conns):
            t.cancel()
        if self._server:
            self._server.close_clients()
            await self._server.wait_closed()

    # ------------------------------------------------------------

    def host_ok(self, host_header):
        if not host_header:
            return False
        h = host_header.lower()
        m = re.match(r"^\[([^\]]+)\](?::\d+)?\Z", h)        # [::1]:8080
        name = m.group(1) if m else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
        if name in ("localhost", "127.0.0.1") or name in self.allow_hosts:
            return True
        try:
            ipaddress.ip_address(name)
            return True
        except ValueError:
            return False

    async def _conn(self, reader, writer):
        task = asyncio.current_task()
        self._conns.add(task)
        try:
            await self._serve_one(reader, writer)
        except (asyncio.CancelledError, ConnectionError, asyncio.IncompleteReadError, TimeoutError):
            pass
        except Exception:  # noqa: BLE001  一個連線出事不能影響別人
            log.exception("a connection of the workbench ended with an error")
        finally:
            self._conns.discard(task)
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def _serve_one(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
        except asyncio.LimitOverrunError:
            return await self._send(writer, Response(b"header too large", 413, "text/plain"))
        if len(head) > MAX_HEADER:
            return await self._send(writer, Response(b"header too large", 413, "text/plain"))
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
            if target[:1] != "/" or target[:2] == "//":        # one way of writing an address: what a proxy in front counts or refuses by its path is the path here, too
                raise ValueError("not a path")
        except ValueError:
            return await self._send(writer, Response(b"bad request", 400, "text/plain"))
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip(" \t").lower()] = v.strip(" \t")      # nothing else is a space in HTTP: another character is part of the name or the value
        path, _, query = target.partition("?")
        if "transfer-encoding" in headers:                    # a body in pieces is not read here: said, and not taken for an empty one
            return await self._send(writer, Response(b"length required", 411, "text/plain"))
        n = int(headers.get("content-length", "0") or 0) if headers.get("content-length", "0").isdigit() else -1
        if n < 0 or n > (UPLOAD_BODY if path in UPLOAD_PATHS and offers.offered("agent") else MAX_BODY):
            return await self._send(writer, Response(b"body too large", 413, "text/plain"))
        body = await asyncio.wait_for(reader.readexactly(n), 15) if n else b""
        req = Request(method.upper(), unquote(path), parse_qs(query), headers, body)
        msg.use(req.lang)                       # what a module of hub/ says during this request (a connection is a task of its own)
        if not self.host_ok(headers.get("host")):
            return await self._send(writer, Response(i18n.t("srv.bad_host", req.lang).encode(), 403, "text/plain; charset=utf-8"))
        if req.method == "POST":
            origin = headers.get("origin")
            if WB_HEADER not in headers or (origin and urlsplit(origin).netloc.lower() != headers.get("host", "").lower()):
                return await self._send(writer, Response(i18n.t("srv.bad_origin", req.lang).encode(), 403, "text/plain; charset=utf-8"))
        if self.front is None:
            res = await self._safely(req, self._dispatch)
        else:
            res = await self._safely(req, lambda req: self.front(req, lambda req: self._safely(req, self._dispatch)))
        if req.method == "HEAD":                              # the headers of the answer to GET, and nothing behind them
            if isinstance(res, Stream):
                res.close()
                res = Response(b"", 200, "text/event-stream; charset=utf-8", res.headers)
            return await self._send(writer, res, body=False)
        if isinstance(res, Stream):
            return await self._stream(writer, res)
        await self._send(writer, res)

    async def _safely(self, req, fn):
        """What `fn` answers, with a refusal or an error as a Response too: a front sees them like every other answer. An error of this program is told by a number, and its log has the rest."""
        try:
            return await fn(req)
        except HttpError as e:
            return json_response({"ok": False, "error": i18n.t(e.message, req.lang, **e.params)}, e.status)
        except Exception:  # noqa: BLE001
            no = secrets.token_hex(4)
            log.exception("%s: %s %s", no, req.method, req.path)
            return json_response({"ok": False, "error": i18n.t("srv.internal", req.lang, no=no)}, 500)

    async def _dispatch(self, req):
        if req.method in ("GET", "HEAD") and req.path == "/vibe.json":
            return json_response({"scripts": list(self.VIBE_SCRIPTS) if self.vibe else [],
                                  "styles": list(self.VIBE_STYLES) if self.vibe else []})
        allowed = []
        for method, rx, fn in self.routes:
            m = rx.fullmatch(req.path)
            if m and (not offers.limited() or offers.offered(routes.kind(method, rx.pattern[1:-1]))):       # the one check of what may be asked here
                if method == req.method or (method == "GET" and req.method == "HEAD"):
                    return await fn(req, *m.groups())
                allowed.append(method)
        if allowed:
            raise HttpError(405, "srv.bad_method", method=req.method)
        if req.method in ("GET", "HEAD") and self.static_dir is not None:
            return self._static(req.path)
        raise HttpError(404, "srv.not_found", path=req.path)

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        if not self.vibe and path in self.VIBE_FILES:
            raise HttpError(404, "srv.not_found", path=path)
        rel = path.lstrip("/")
        try:
            p = (self.static_dir / rel).resolve()
            found = self.static_dir.resolve() in p.parents and p.is_file()
        except (ValueError, OSError):            # no name of a file: a zero byte in it, or too long
            found = False
        if not found:
            raise HttpError(404, "srv.not_found", path=path)
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype += "; charset=utf-8"
        data = p.read_bytes()
        return Response(data, 200, ctype)

    async def _send(self, writer, res, body=True):
        data = res.body
        head = ["HTTP/1.1 %d %s" % (res.status, STATUS.get(res.status, "OK")), "Content-Type: " + res.ctype,
                "Content-Length: %d" % len(data), "Cache-Control: no-store", "Connection: close",
                "X-Content-Type-Options: nosniff", "Referrer-Policy: no-referrer"]
        for k, v in res.headers.items():
            head.append("%s: %s" % (k, v))
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + (data if body else b""))
        await writer.drain()

    async def _stream(self, writer, stream):
        self.streams.add(stream)
        try:
            writer.write(("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\nCache-Control: no-store\r\n"
                          "Connection: keep-alive\r\nX-Accel-Buffering: no\r\n%s\r\n" % "".join("%s: %s\r\n" % h for h in stream.headers.items())).encode("latin-1"))
            writer.write(b"retry: 2000\n\n")
            await writer.drain()
            while not stream.closed:
                try:
                    event, obj = await asyncio.wait_for(stream.q.get(), 15)
                except asyncio.TimeoutError:
                    writer.write(b": keepalive\n\n")
                    await writer.drain()
                    continue
                if event is None and obj is None:
                    break
                writer.write(b"event: %s\ndata: %s\n\n" % (str(event).encode("utf-8"), json_bytes(obj)))
                await writer.drain()
        finally:
            stream.closed = True
            self.streams.discard(stream)
