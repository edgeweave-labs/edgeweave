"""A Python device that borrows the Hub's network (docs/reference/borrow-http.md): the 407 dance of deps/edgeweave-sdk/docs/reference/borrow-http-auth.md over a
BorrowLink HTTP-profile session, for the platform's tests and for the device products' tests that need a real Hub to talk to.

    hub = Hub(token, keys={"metalio-1": KEY}, lan_listen=("127.0.0.1", 0), borrow_http=BorrowHttp(upstream=fake))
    await hub.start()
    dev = BorrowClient("127.0.0.1", hub.lan_port, "metalio-1", KEY, app="brief")
    r = await dev.request("GET", "http://example.com/a", headers="Accept: */*")     # r.status, r.body, r.header("content-type"), r.truncated
    # a refusal raises Refused(reason) (the BorrowLink RESET reason, wire.RESET_*); r.sessions says how many sessions the call took

`exchange` is the low level: one session, one request message you built, the answer or the RESET (for tests that tamper with a request).
"""
import asyncio

from hub import ids
from link import borrow_auth as A
from link import http as H
from link import session, wire

LIM = H.Limits(1 << 16, 1 << 16, 1 << 20)


class Refused(Exception):
    def __init__(self, reason):
        super().__init__("RESET %s" % wire.RESET_NAMES.get(reason, hex(reason)))
        self.reason = reason


class Response:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, bytes(headers), bytes(body)

    def header(self, name):
        for ln in self.headers.decode("utf-8").split("\r\n"):
            n, _sep, v = ln.partition(":")
            if n.strip().lower() == name.lower():
                return v.strip()
        return None

    @property
    def truncated(self):
        return self.header(A.TRUNCATED) == "1"


class BorrowClient:
    def __init__(self, host, port, name, key, app="app", node_id=None, max_rx=session.DEFAULT_MAX_RX, timeout=10.0, net="auto"):
        self.host, self.port, self.name, self.key, self.app, self.net = host, port, name, key, app, net
        self.node_id = node_id if node_id is not None else ids.node_id_for(name)
        self.max_rx, self.timeout = max_rx, timeout
        self.nonce = None                    # the one nonce the next request may use (from a 407 or a nextnonce)
        self.sessions = 0
        self.hub_id = None

    async def exchange(self, method, url, headers=b"", body=b"", node_id=None):
        """One session: send the request message (method is the BorrowLink code or its name; headers are the whole header block as written, the first line included)."""
        code = H.METHOD_CODES[method] if isinstance(method, str) else method
        head = H.encode_request(code, url, headers, H.Limits(1 << 16, 1 << 16, 0))
        r, w = await asyncio.open_connection(self.host, self.port)
        self.sessions += 1
        try:
            s = await session.initiate(r, w, self.node_id if node_id is None else node_id, profile=wire.PROFILE_HTTP, max_rx=self.max_rx, max_message=1 << 20)
            self.hub_id = s.peer_node_id
            await s.send_message(head + bytes(body), end_stream=True)
            try:
                raw = await asyncio.wait_for(s.recv_message(), self.timeout)
            except session.LinkReset as e:
                raise Refused(e.reason) from None
            except session.LinkClosed:
                raise Refused(wire.RESET_PROTOCOL_ERROR) from None
            resp = H.decode_response(raw, LIM)
            return Response(resp["status"], resp["headers"], resp["body"])
        except session.LinkReset as e:
            raise Refused(e.reason) from None
        finally:
            w.close()

    def signed(self, method, url, rest, body, max_bytes, timeout_s, nonce):
        """The header block of a request with a proof: the Proxy-Authorization line first, then `rest` (header text, CRLF between lines)."""
        code = H.METHOD_CODES[method] if isinstance(method, str) else method
        params = A.params_text(self.name, self.app, self.net, max_bytes, timeout_s, nonce)
        rest = rest.encode("utf-8") if isinstance(rest, str) else bytes(rest)
        p = A.proof(self.key, self.node_id, self.hub_id, params, code, url, rest, bytes(body))
        line = A.header_line(params, p).encode("ascii")
        return line + (b"\r\n" + rest if rest else b"")

    async def challenge(self):
        """The probe: the smallest request, to be given a nonce."""
        r = await self.exchange("OPTIONS", A.PROBE_URL, A.probe_line(self.name))
        nonce = A.find_nonce(r.headers, A.CHALLENGE, "nonce")
        if r.status != 407 or nonce is None:
            raise Refused(wire.RESET_PROTOCOL_ERROR)
        self.nonce = nonce
        return nonce

    async def request(self, method, url, headers="", body=b"", max_bytes=8192, timeout_s=10):
        """The whole dance: a nonce when there is none, the proof, one retry on a 407 (a spent or old nonce)."""
        headers = headers.encode("utf-8") if isinstance(headers, str) else bytes(headers)
        for _attempt in range(2):
            if self.nonce is None:
                await self.challenge()
            nonce, self.nonce = self.nonce, None
            block = self.signed(method, url, headers, body, max_bytes, timeout_s, nonce)
            r = await self.exchange(method, url, block, body)
            nxt = A.find_nonce(r.headers, A.INFO, "nextnonce")
            if r.status == 407:
                self.nonce = A.find_nonce(r.headers, A.CHALLENGE, "nonce")
                continue
            self.nonce = nxt
            return r
        raise Refused(wire.RESET_SECURITY_ERROR)
