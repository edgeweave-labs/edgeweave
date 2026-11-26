"""hub.borrowhttp: the Hub lends its network to a device that has none (BorrowLink's HTTP profile, docs/reference/borrow-http.md).

A device sends one HTTP request over a BorrowLink session (profile HTTP, PROTOCOL.md section 9); the Hub makes the request and sends the answer back on the same
session. The wire format is BorrowLink's (link/http.py is the codec); how a request proves who sent it is EdgeWeave's convention in
deps/edgeweave-sdk/docs/reference/borrow-http-auth.md (link/borrow_auth.py defines it, the device side is firmware/ew_system/borrow_net.c). This module owns what
the Hub does with a request that proved itself, and nothing else:

- the nonces it issues (16 random bytes, valid once, 60 seconds, a few per node and a bounded number overall);
- the checks, in this order: the node name has a key and its node_id is the one in HELLO; the nonce is one the Hub issued for that node; the proof matches;
  the node-level `network` policy allows; the app's own answer (`net`, as the device reports it) is `auto` (hub/devbind.py owns that decision);
  the request is inside the ceilings of the Wi-Fi route (the system layer's `net.http`: url 512 bytes, headers 1024, body 8192, timeout 1 to 30 seconds,
  response 32768 bytes) and aims at an http or https address that is not the Hub's own machine or a link-local one;
- the answer: the upstream status, Content-Type, Content-Length, ETag and Last-Modified (at most 512 bytes), the body up to the size the app asked for (a longer one
  is cut and the answer says so in `EdgeWeave-Truncated`), and the nonce for the next request.

A refusal is the BorrowLink RESET that fits (REJECTED, LIMIT_EXCEEDED, NO_NETWORK, UPSTREAM_FAILED, UPSTREAM_TIMEOUT, SECURITY_ERROR); the only HTTP-level refusal is the 407
that asks for a proof. The trace names the node, the app, the method, the host (never the path, headers or body), the status and the sizes, and never a key, a nonce or a proof.

The fetch itself is injectable (`upstream`): a callable taking an `UpstreamRequest` and returning an `UpstreamResult` (it may be a coroutine function) or raising
`UpstreamError`. The default one uses the standard library and refuses targets that resolve to the Hub's own machine, at connect time, so a name cannot be pointed
at it after the check.
"""
import asyncio
import hmac
import http.client
import inspect
import ipaddress
import os
import socket
import ssl
import time
import urllib.parse
from collections import OrderedDict

from hub import ids
from hub.devbind import lend_decision
from link import borrow_auth as A
from link import http as H
from link import session, wire

# The ceilings of the Wi-Fi route: firmware/ew_system/ew_system.h (EW_HTTP_*) and prov_net.c (URL_MAX). The device checks them before it asks; the Hub checks them again.
URL_MAX = 512
HEADERS_MAX = 1024
BODY_MAX = 8192
TIMEOUT_MAX_S = 30
RESPONSE_MAX = 32768
RESPONSE_HEADERS_MAX = 512
AUTH_LINE_MAX = 512                    # room for the Proxy-Authorization line in front of the headers the app wrote
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
KEEP_HEADERS = ("content-type", "content-length", "etag", "last-modified")
DROP_REQUEST_HEADERS = ("host", "connection", "content-length", "transfer-encoding", "keep-alive", "upgrade", "te", "trailer")
MAX_REQUEST = H.REQUEST_FIXED_SIZE + URL_MAX + AUTH_LINE_MAX + HEADERS_MAX + 2 + BODY_MAX    # the largest request message the session accepts
REQUEST_WAIT_S = 30.0                  # a request over a slow link (BLE): from the end of the handshake to its last frame
NONCE_TTL_S = 60.0
NONCES_PER_NODE = 8
NONCES_TOTAL = 512
REDIRECTS = 4

LIM = H.Limits(URL_MAX, AUTH_LINE_MAX + HEADERS_MAX + 2, BODY_MAX)


class UpstreamError(Exception):
    """kind: rejected (the target is not allowed), no_network (nothing could be resolved or reached), timeout, failed (no valid HTTP answer)."""

    def __init__(self, kind, msg=""):
        super().__init__("%s%s" % (kind, (": " + msg) if msg else ""))
        self.kind = kind


RESET_OF_KIND = {"rejected": wire.RESET_REJECTED, "no_network": wire.RESET_NO_NETWORK, "timeout": wire.RESET_UPSTREAM_TIMEOUT,
                 "failed": wire.RESET_UPSTREAM_FAILED}


class UpstreamRequest:
    def __init__(self, method, url, headers, body, timeout, max_bytes):
        self.method, self.url, self.headers, self.body = method, url, headers, body    # headers: [(name, value)] without the hop-by-hop ones
        self.timeout, self.max_bytes = timeout, max_bytes


class UpstreamResult:
    def __init__(self, status, headers=(), body=b"", truncated=False):
        self.status, self.headers, self.body, self.truncated = status, list(headers), bytes(body), truncated    # headers: [(name, value)]


class Refused(Exception):
    """A request the Hub does not carry out: the RESET to end the session with, and a short reason for the trace."""

    def __init__(self, reset, why):
        super().__init__(why)
        self.reset, self.why = reset, why


# ---------------------------------------------------------------- targets

def forbidden_address(ip):
    """True for an address the Hub never fetches for a device: its own machine (loopback, unspecified) and link-local. LAN addresses are fine: the Wi-Fi route reaches them too."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        a = a.ipv4_mapped
    return a.is_loopback or a.is_unspecified or a.is_link_local


def check_target(url):
    """(scheme, host, port) of an allowed URL; Refused otherwise. Names are checked when they are resolved (the default upstream); literal addresses and `localhost` here."""
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise Refused(wire.RESET_REJECTED, "scheme")
    host = p.hostname.rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if (literal and forbidden_address(host)) or host == "localhost" or host.endswith(".localhost"):
        raise Refused(wire.RESET_REJECTED, "target")
    try:
        port = p.port or (443 if p.scheme == "https" else 80)
    except ValueError:
        raise Refused(wire.RESET_REJECTED, "target") from None
    return p.scheme, host, port


# ---------------------------------------------------------------- the default upstream

class _Guarded:
    """Mixin for http.client connections: resolve here and connect to an address that is allowed, so the check and the connection cannot disagree."""

    def connect(self):
        deadline = self._deadline
        try:
            infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise UpstreamError("no_network", "cannot resolve") from e
        ok = [i for i in infos if not forbidden_address(i[4][0])]
        if not ok:
            raise UpstreamError("rejected", "target")
        last = None
        for fam, typ, proto, _canon, addr in ok:
            left = deadline - time.monotonic()
            if left <= 0:
                raise UpstreamError("timeout")
            try:
                s = socket.socket(fam, typ, proto)
                s.settimeout(left)
                s.connect(addr)
                self.sock = s
                return
            except socket.timeout as e:
                last = UpstreamError("timeout")
                last.__cause__ = e
            except OSError as e:
                last = UpstreamError("no_network", "cannot connect")
                last.__cause__ = e
        raise last


class _Conn(_Guarded, http.client.HTTPConnection):
    pass


class _TlsConn(_Guarded, http.client.HTTPSConnection):
    def connect(self):
        _Guarded.connect(self)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


def default_upstream(req):
    """Standard-library fetch with a deadline over everything (resolving, connecting, every redirect and read), redirects followed a few hops like the Wi-Fi client."""
    deadline = time.monotonic() + req.timeout
    method, url, body = req.method, req.url, req.body
    headers = list(req.headers)
    for _hop in range(REDIRECTS + 1):
        try:
            scheme, host, port = check_target(url)
        except Refused as e:
            raise UpstreamError("rejected", e.why) from None
        left = deadline - time.monotonic()
        if left <= 0:
            raise UpstreamError("timeout")
        conn = (_TlsConn(host, port, timeout=left, context=ssl.create_default_context()) if scheme == "https" else _Conn(host, port, timeout=left))
        conn._deadline = deadline
        try:
            p = urllib.parse.urlsplit(url)
            path = (p.path or "/") + (("?" + p.query) if p.query else "")
            conn.putrequest(method, path, skip_accept_encoding=True)
            for k, v in headers:
                conn.putheader(k, v)
            conn.putheader("Connection", "close")
            if body or method in ("POST", "PUT", "PATCH"):
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body or None)
            conn.sock.settimeout(max(0.05, deadline - time.monotonic()))
            resp = conn.getresponse()
            status = resp.status
            if status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
                url = urllib.parse.urljoin(url, resp.getheader("Location"))
                if status in (301, 302, 303) and method != "HEAD":
                    method, body = "GET", b""
                    headers = [(k, v) for k, v in headers if k.lower() not in ("content-type",)]
                continue
            data = b"" if method == "HEAD" else resp.read(req.max_bytes + 1)
            truncated = len(data) > req.max_bytes
            return UpstreamResult(status, resp.getheaders(), data[:req.max_bytes], truncated)
        except UpstreamError:
            raise
        except socket.timeout as e:
            raise UpstreamError("timeout") from e
        except (http.client.HTTPException, ssl.SSLError, OSError) as e:
            raise UpstreamError("failed", type(e).__name__) from e
        finally:
            conn.close()
    raise UpstreamError("failed", "too many redirects")


# ---------------------------------------------------------------- the executor

class BorrowHttp:
    """One per Hub. `upstream`: the fetch (default_upstream). `clock` is the monotonic clock for the nonces."""

    def __init__(self, upstream=None, clock=time.monotonic, nonce_ttl=NONCE_TTL_S):
        self.upstream = upstream or default_upstream
        self.clock = clock
        self.nonce_ttl = nonce_ttl
        self._nonces = OrderedDict()           # nonce bytes -> (node name, expiry); oldest first
        self.hub = None

    def attach(self, hub):
        self.hub = hub

    # ------------------------------------------------------------ nonces

    def _forget_expired(self):
        now = self.clock()
        while self._nonces:
            n, (_node, exp) = next(iter(self._nonces.items()))
            if exp > now:
                break
            del self._nonces[n]

    def issue(self, node):
        """A new nonce for `node`: a few per node and a bounded number overall (the oldest go first), each valid once."""
        self._forget_expired()
        mine = [n for n, (who, _e) in self._nonces.items() if who == node]
        for n in mine[:max(0, len(mine) - NONCES_PER_NODE + 1)]:
            del self._nonces[n]
        while len(self._nonces) >= NONCES_TOTAL:
            self._nonces.popitem(last=False)
        nonce = os.urandom(A.NONCE_LEN)
        self._nonces[nonce] = (node, self.clock() + self.nonce_ttl)
        return nonce

    def take(self, nonce, node):
        """True when `nonce` was issued for `node` and is still valid; it is spent either way."""
        self._forget_expired()
        entry = self._nonces.pop(bytes(nonce), None)
        return entry is not None and entry[0] == node

    # ------------------------------------------------------------ the session

    async def serve(self, hub, sess):
        """One HTTP-profile session of an authenticated listener: read the request, answer it, close. Never raises (the connection is the Hub's to close)."""
        t0 = time.monotonic()
        node, app, method_name, host = None, None, None, None
        try:
            try:
                raw = await asyncio.wait_for(sess.recv_message(), REQUEST_WAIT_S)
            except (session.LinkClosed, session.LinkReset):
                hub.trace.emit("borrow_http_refused", node_id=sess.peer_node_id, reason="link", node=None, app=None)
                return
            except asyncio.TimeoutError:
                hub.trace.emit("borrow_http_refused", node_id=sess.peer_node_id, reason="no request in time", node=None, app=None)
                await sess.reset(wire.RESET_PROTOCOL_ERROR)
                return
            try:
                reply, info = await self._handle(hub, sess, raw)
            except Refused as e:
                info = getattr(e, "info", {})
                hub.trace.emit("borrow_http_refused", node_id=sess.peer_node_id, reason=e.why, node=info.get("node"), app=info.get("app"))
                await sess.reset(e.reset)
                return
            node, app, method_name, host = info.get("node"), info.get("app"), info.get("method"), info.get("host")
            await sess.send_message(reply, end_stream=True)
            if info["status"] == 407:                                 # asked for a proof, nothing was carried out
                hub.trace.emit("borrow_http_challenge", node_id=sess.peer_node_id, node=node, why=info["outcome"])
                return
            hub.trace.emit("borrow_http", node_id=sess.peer_node_id, node=node, app=app, method=method_name, host=host, status=info["status"],
                           bytes=info["bytes"], ms=int((time.monotonic() - t0) * 1000), outcome=info["outcome"])
        except (ConnectionError, OSError, session.LinkClosed, session.LinkReset):
            pass
        finally:
            await sess.close()

    def _answer(self, status, header_lines, body):
        head = H.encode_response(status, "\r\n".join(header_lines))
        return head + body

    async def _handle(self, hub, sess, raw):
        try:
            req = H.decode_request(raw, LIM)
        except H.HttpError as e:
            raise Refused(wire.RESET_LIMIT_EXCEEDED if e.code == "LIMIT_EXCEEDED" else wire.RESET_PROTOCOL_ERROR, "request " + e.code.lower()) from None
        first, rest = A.split_headers(req["headers"])
        try:
            line = A.parse_line(first) if first is not None else None
        except A.AuthError:
            line = None
        if line is None:                                           # not even a claim of who is asking: say how to ask
            return self._challenge_reply(None), {"status": 407, "bytes": 0, "outcome": "challenge"}
        node = line["node"]
        info = {"node": node, "app": line.get("app")}
        key = hub.keys.by_name.get(node)
        if key is None or ids.node_id_for(node) != sess.peer_node_id:
            e = Refused(wire.RESET_SECURITY_ERROR, "unknown node or node_id")
            e.info = info
            raise e
        if "proof" not in line:                                    # the probe: a claim without a proof
            return self._challenge_reply(node), dict(info, status=407, bytes=0, outcome="challenge")
        try:
            return await self._execute(hub, sess, key, line, req, rest, info)
        except Refused as e:
            e.info = info
            raise

    def _challenge_reply(self, node):
        lines = []
        if node is not None:
            lines.append(A.challenge_line(self.issue(node)))
        else:
            lines.append("%s: %s" % (A.CHALLENGE, A.SCHEME))
        return self._answer(407, lines, b"")

    async def _execute(self, hub, sess, key, line, req, rest, info):
        node = line["node"]
        fresh = self.take(line["nonce"], node)
        want = A.proof(key, sess.peer_node_id, hub.hub_id, line["params"], req["method"], req["url"], rest, req["body"])
        if not hmac.compare_digest(want, line["proof"]):
            raise Refused(wire.RESET_SECURITY_ERROR, "proof")
        if not fresh:                                              # a proper request on a nonce that is spent or old: ask again, nothing is done
            return self._challenge_reply(node), dict(info, status=407, bytes=0, outcome="stale nonce")
        # ---- permission: the node-level policy, then the app's own answer
        # (the one filter point of everything the Hub lends: hub/devbind.py lend_decision, the one hub.bind's check uses too)
        why = lend_decision(hub, "app:%s@%s" % (line["app"], node), "network", "net.http", "request", line["net"], line["app"])
        if why is not None:
            raise Refused(wire.RESET_REJECTED, "policy" if "the Hub does not lend" in why else "app permission: " + line["net"])
        # ---- ceilings
        method_name = H.METHODS[req["method"]]
        if method_name not in METHODS:
            raise Refused(wire.RESET_REJECTED, "method")
        if len(rest) > HEADERS_MAX:
            raise Refused(wire.RESET_LIMIT_EXCEEDED, "headers")
        if len(req["body"]) > BODY_MAX:
            raise Refused(wire.RESET_LIMIT_EXCEEDED, "body")
        url = req["url"].decode("utf-8")
        if len(req["url"]) > URL_MAX:
            raise Refused(wire.RESET_LIMIT_EXCEEDED, "url")
        _scheme, host, _port = check_target(url)
        info.update(method=method_name, host=host)
        timeout = max(1, min(line["timeout"], TIMEOUT_MAX_S))
        max_bytes = max(1, min(line["max"], RESPONSE_MAX))
        headers = self._request_headers(rest)
        up = UpstreamRequest(method_name, url, headers, req["body"], timeout, max_bytes)
        try:
            res = await asyncio.wait_for(self._fetch(up), timeout + 0.5)
        except asyncio.TimeoutError:
            raise Refused(wire.RESET_UPSTREAM_TIMEOUT, "upstream timeout") from None
        except UpstreamError as e:
            raise Refused(RESET_OF_KIND.get(e.kind, wire.RESET_UPSTREAM_FAILED), "upstream " + e.kind) from None
        if not isinstance(res.status, int) or not 100 <= res.status <= 599:
            raise Refused(wire.RESET_UPSTREAM_FAILED, "upstream status")
        body = b"" if method_name == "HEAD" else res.body[:max_bytes]
        truncated = bool(res.truncated) or len(res.body) > max_bytes
        out = self._response_headers(res.headers)
        if truncated:
            out.append("%s: 1" % A.TRUNCATED)
        out.append(A.next_nonce_line(self.issue(node)))
        info.update(status=res.status, bytes=len(body), outcome="truncated" if truncated else "ok")
        return self._answer(res.status, out, body), info

    async def _fetch(self, up):
        if inspect.iscoroutinefunction(self.upstream):
            r = await self.upstream(up)
        else:
            r = await asyncio.get_running_loop().run_in_executor(None, self.upstream, up)    # a blocking fetch must not stop the Hub
            if inspect.isawaitable(r):
                r = await r
        if r is None:
            raise UpstreamError("failed")
        return r

    @staticmethod
    def _request_headers(rest):
        """The headers the app wrote: [(name, value)] without the hop-by-hop ones (the Hub's own connection decides those)."""
        out = []
        for ln in bytes(rest).decode("utf-8").split("\r\n"):
            if not ln:
                continue
            name, _sep, value = ln.partition(":")
            name = name.strip()
            if name.lower() in DROP_REQUEST_HEADERS or name.lower().startswith("proxy-"):
                continue
            out.append((name, value.strip()))
        return out

    @staticmethod
    def _response_headers(pairs):
        """Content-Type, Content-Length, ETag, Last-Modified, in the order they came, at most RESPONSE_HEADERS_MAX bytes together; a value that cannot be sent is left out."""
        out, used = [], 0
        for name, value in pairs:
            if str(name).lower() not in KEEP_HEADERS:
                continue
            value = "".join(ch for ch in str(value) if ch >= " " and ch != "\x7f").strip()
            ln = "%s: %s" % (name, value)
            try:
                if not H.headers_valid(ln.encode("utf-8")):
                    continue
            except UnicodeEncodeError:
                continue
            if used + len(ln.encode("utf-8")) + 2 > RESPONSE_HEADERS_MAX:
                continue
            used += len(ln.encode("utf-8")) + 2
            out.append(ln)
        return out
