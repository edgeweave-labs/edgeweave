"""The Hub lends its network (hub/borrowhttp.py, docs/reference/borrow-http.md): the proof, the nonces, the permission, the ceilings, the answer. No real network:
the fetch is a fake, and the one test of the default fetch aims at a local port it must refuse."""
import asyncio
import json
import socket
import unittest
from unittest import mock

from hub import borrowhttp as B
from hub import ids
from hub.hub import Hub
from link import borrow_auth as A
from link import session, wire
from tests.support_borrow import BorrowClient, Refused

TOKEN = "local-token"
KEY = bytes.fromhex("33" * 32)
KEY2 = bytes.fromhex("44" * 32)
URL = "http://example.test/data?x=secret-path"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class Fake:
    """The upstream: records what the Hub asked for and answers with what a test set."""

    def __init__(self, status=200, headers=(("Content-Type", "text/plain"),), body=b"hello", error=None, delay=0.0):
        self.calls, self.status, self.headers, self.body, self.error, self.delay = [], status, list(headers), body, error, delay

    async def __call__(self, req):
        self.calls.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise B.UpstreamError(self.error)
        return B.UpstreamResult(self.status, self.headers, self.body)


async def start(fake=None, keys=None, **kw):
    fake = fake or Fake()
    hub = Hub(TOKEN, keys=keys or {"metalio-1": KEY, "metalio-2": KEY2}, lan_listen=("127.0.0.1", 0), borrow_http=B.BorrowHttp(upstream=fake, **kw))
    await hub.start()
    return hub, fake


def device(hub, name="metalio-1", key=KEY, **kw):
    kw.setdefault("app", "brief")
    return BorrowClient("127.0.0.1", hub.lan_port, name, key, **kw)


def reason(coro_result):
    return coro_result.reason


class Dance(unittest.TestCase):
    def test_probe_gets_a_407_and_fetches_nothing(self):
        async def go():
            hub, fake = await start()
            try:
                d = device(hub)
                nonce = await d.challenge()
                self.assertEqual(len(nonce), 16)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_a_request_is_carried_out_and_the_answer_comes_back(self):
        async def go():
            hub, fake = await start(Fake(200, [("Content-Type", "text/plain"), ("ETag", '"x"')], b"hello"))
            try:
                d = device(hub)
                r = await d.request("GET", URL, "Accept: */*")
                self.assertEqual((r.status, r.body), (200, b"hello"))
                self.assertEqual(r.header("content-type"), "text/plain")
                self.assertEqual(d.sessions, 2)                              # the probe and the request
                (c,) = fake.calls
                self.assertEqual((c.method, c.url, c.headers, c.body, c.timeout, c.max_bytes), ("GET", URL, [("Accept", "*/*")], b"", 10, 8192))
                ev = [e for e in hub.trace.events if e["ev"] == "borrow_http"]
                self.assertEqual([(e["node"], e["app"], e["method"], e["host"], e["status"], e["bytes"], e["outcome"]) for e in ev],
                                 [("metalio-1", "brief", "GET", "example.test", 200, 5, "ok")])
            finally:
                await hub.stop()
        run(go())

    def test_the_next_nonce_saves_the_probe(self):
        async def go():
            hub, fake = await start()
            try:
                d = device(hub)
                await d.request("GET", URL)
                self.assertEqual(d.sessions, 2)
                r = await d.request("POST", URL, "Content-Type: text/plain", b"hi")
                self.assertEqual(r.status, 200)
                self.assertEqual(d.sessions, 3)                              # no probe the second time
                self.assertEqual([c.method for c in fake.calls], ["GET", "POST"])
                self.assertEqual(fake.calls[1].body, b"hi")
            finally:
                await hub.stop()
        run(go())

    def test_post_with_a_body_and_head_without(self):
        async def go():
            hub, fake = await start(Fake(200, [("Content-Length", "5")], b"hello"))
            try:
                d = device(hub)
                r = await d.request("HEAD", URL)
                self.assertEqual((r.status, r.body), (200, b""))
                self.assertEqual(r.header("content-length"), "5")
                r = await d.request("PUT", URL, body=b"x" * 8192)
                self.assertEqual(r.status, 200)
            finally:
                await hub.stop()
        run(go())

    def test_a_4xx_is_a_response(self):
        async def go():
            hub, _fake = await start(Fake(404, [], b"no"))
            try:
                r = await device(hub).request("GET", URL)
                self.assertEqual((r.status, r.body), (404, b"no"))
            finally:
                await hub.stop()
        run(go())


class Nonces(unittest.TestCase):
    def _signed(self, d, rest=b"", body=b"", url=URL, method="GET", nonce=None):
        return d.signed(method, url, rest, body, 8192, 10, nonce)

    def test_a_spent_nonce_gets_a_new_407_and_nothing_is_fetched(self):
        async def go():
            hub, fake = await start()
            try:
                d = device(hub)
                nonce = await d.challenge()
                block = self._signed(d, nonce=nonce)
                r = await d.exchange("GET", URL, block)
                self.assertEqual(r.status, 200)
                again = await d.exchange("GET", URL, block)                  # the same bytes again: a replay
                self.assertEqual(again.status, 407)
                self.assertIsNotNone(A.find_nonce(again.headers, A.CHALLENGE, "nonce"))
                self.assertEqual(len(fake.calls), 1)
            finally:
                await hub.stop()
        run(go())

    def test_an_old_nonce_is_refused_and_the_client_asks_again(self):
        async def go():
            now = [0.0]
            hub, fake = await start(clock=lambda: now[0], nonce_ttl=60.0)
            try:
                d = device(hub)
                await d.request("GET", URL)
                self.assertIsNotNone(d.nonce)
                now[0] += 61.0                                               # the nextnonce it holds is old now
                r = await d.request("GET", URL)
                self.assertEqual(r.status, 200)
                self.assertEqual(len(fake.calls), 2)
                self.assertEqual(d.sessions, 2 + 2)                          # probe+request, then request (407), request
            finally:
                await hub.stop()
        run(go())

    def test_a_nonce_belongs_to_the_node_it_was_issued_for(self):
        async def go():
            hub, fake = await start()
            try:
                d1, d2 = device(hub), device(hub, "metalio-2", KEY2)
                await d1.challenge()
                await d2.challenge()
                d2.nonce = d1.nonce                                          # the other device's nonce
                r = await d2.exchange("GET", URL, self._signed(d2, nonce=d2.nonce) if d2.hub_id else b"")
                self.assertEqual(r.status, 407)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_the_tables_are_bounded(self):
        hub = Hub(TOKEN, keys={"a": KEY}, lan_listen=("127.0.0.1", 0))
        b = hub.borrow_http
        first = b.issue("a")
        for _ in range(20):
            b.issue("a")
        self.assertFalse(b.take(first, "a"))                                 # the oldest of one node went when it asked for too many
        self.assertLessEqual(sum(1 for (n, _e) in b._nonces.values() if n == "a"), B.NONCES_PER_NODE)
        for i in range(B.NONCES_TOTAL + 50):
            b.issue("n%d" % (i % 100))
        self.assertLessEqual(len(b._nonces), B.NONCES_TOTAL)


class Tamper(unittest.TestCase):
    def _case(self, mutate, expect):
        async def go():
            hub, fake = await start()
            try:
                d = device(hub)
                nonce = await d.challenge()
                rest, body = b"X-A: 1", b"body-a"
                block = d.signed("POST", URL, rest, body, 8192, 10, nonce)
                args = {"method": "POST", "url": URL, "block": block, "body": body}
                mutate(args)
                with self.assertRaises(Refused) as c:
                    await d.exchange(args["method"], args["url"], args["block"], args["body"])
                self.assertEqual(c.exception.reason, expect)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_url(self):
        self._case(lambda a: a.update(url="http://example.test/other"), wire.RESET_SECURITY_ERROR)

    def test_body(self):
        self._case(lambda a: a.update(body=b"body-b"), wire.RESET_SECURITY_ERROR)

    def test_a_header(self):
        self._case(lambda a: a.update(block=a["block"].replace(b"X-A: 1", b"X-A: 2")), wire.RESET_SECURITY_ERROR)

    def test_an_added_header(self):
        self._case(lambda a: a.update(block=a["block"] + b"\r\nX-B: 1"), wire.RESET_SECURITY_ERROR)

    def test_the_method(self):
        self._case(lambda a: a.update(method="PUT"), wire.RESET_SECURITY_ERROR)

    def test_the_app_in_the_parameters(self):
        self._case(lambda a: a.update(block=a["block"].replace(b'app="brief"', b'app="other"')), wire.RESET_SECURITY_ERROR)

    def test_a_flipped_proof(self):
        def flip(a):
            i = a["block"].index(b'proof="') + 7
            a["block"] = a["block"][:i] + (b"0" if a["block"][i:i + 1] != b"0" else b"1") + a["block"][i + 1:]
        self._case(flip, wire.RESET_SECURITY_ERROR)


class Identity(unittest.TestCase):
    def test_unknown_node_is_reset_with_security_error(self):
        async def go():
            hub, fake = await start()
            try:
                with self.assertRaises(Refused) as c:
                    await device(hub, "stranger", bytes(32)).request("GET", URL)
                self.assertEqual(c.exception.reason, wire.RESET_SECURITY_ERROR)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_a_wrong_key_is_reset_with_security_error(self):
        async def go():
            hub, fake = await start()
            try:
                with self.assertRaises(Refused) as c:
                    await device(hub, "metalio-1", KEY2).request("GET", URL)
                self.assertEqual(c.exception.reason, wire.RESET_SECURITY_ERROR)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_a_node_id_that_is_not_the_names_is_refused(self):
        async def go():
            hub, fake = await start()
            try:
                with self.assertRaises(Refused) as c:
                    await device(hub, node_id=ids.node_id_for("metalio-2")).request("GET", URL)
                self.assertEqual(c.exception.reason, wire.RESET_SECURITY_ERROR)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_a_request_without_any_claim_is_asked_for_a_proof(self):
        async def go():
            hub, fake = await start()
            try:
                d = device(hub)
                r = await d.exchange("GET", URL, b"Accept: */*")
                self.assertEqual(r.status, 407)
                self.assertIsNone(A.find_nonce(r.headers, A.CHALLENGE, "nonce"))
                r = await d.exchange("GET", URL, b"")
                self.assertEqual(r.status, 407)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_the_token_listener_does_not_take_http(self):
        async def go():
            hub, fake = await start()
            try:
                r, w = await asyncio.open_connection("127.0.0.1", hub.port)
                with self.assertRaises(session.LinkReset) as c:
                    await session.initiate(r, w, ids.node_id_for("metalio-1"), profile=wire.PROFILE_HTTP)
                self.assertEqual(c.exception.reason, wire.RESET_UNSUPPORTED_PROFILE)
                w.close()
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_it_can_be_turned_off(self):
        async def go():
            hub = Hub(TOKEN, keys={"metalio-1": KEY}, lan_listen=("127.0.0.1", 0), borrow_http=False)
            await hub.start()
            try:
                self.assertIsNone(hub.borrow_http)
                with self.assertRaises(Refused) as c:
                    await device(hub).request("GET", URL)
                self.assertEqual(c.exception.reason, wire.RESET_UNSUPPORTED_PROFILE)
            finally:
                await hub.stop()
        run(go())

    def test_it_is_on_by_default_with_the_lan_listener_and_off_without(self):
        self.assertIsInstance(Hub(TOKEN, keys={"a": KEY}, lan_listen=("127.0.0.1", 0)).borrow_http, B.BorrowHttp)
        self.assertIsNone(Hub(TOKEN).borrow_http)


class Permission(unittest.TestCase):
    def test_the_node_level_policy_can_say_no(self):
        async def go():
            hub, fake = await start()
            try:
                hub.policy.set("network", "deny")
                with self.assertRaises(Refused) as c:
                    await device(hub).request("GET", URL)
                self.assertEqual(c.exception.reason, wire.RESET_REJECTED)
                self.assertEqual(fake.calls, [])
                self.assertIn("policy", [e["reason"] for e in hub.trace.events if e["ev"] == "borrow_http_refused"])
            finally:
                await hub.stop()
        run(go())

    def test_an_app_that_is_not_allowed_is_not_served(self):
        async def go():
            hub, fake = await start()
            try:
                for mode in ("ask", "deny"):
                    with self.assertRaises(Refused) as c:
                        await device(hub, net=mode).request("GET", URL)
                    self.assertEqual(c.exception.reason, wire.RESET_REJECTED)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_one_decision_function_owns_the_per_app_answer(self):
        from hub.devbind import app_permission_error
        c = Hub(TOKEN).c
        self.assertIsNone(app_permission_error(c, "auto", "x", "network"))
        self.assertTrue(app_permission_error(c, "deny", "x", "network").startswith("denied:"))
        self.assertTrue(app_permission_error(c, "ask", "x", "network").startswith("ask:"))


class Ceilings(unittest.TestCase):
    def _refused(self, expect, method="GET", url=URL, headers="", body=b"", max_bytes=8192, timeout_s=10):
        async def go():
            hub, fake = await start()
            try:
                with self.assertRaises(Refused) as c:
                    await device(hub).request(method, url, headers, body, max_bytes, timeout_s)
                self.assertEqual(c.exception.reason, expect)
                self.assertEqual(fake.calls, [])
            finally:
                await hub.stop()
        run(go())

    def test_url_too_long(self):
        self._refused(wire.RESET_LIMIT_EXCEEDED, url="http://example.test/" + "a" * 500)

    def test_url_at_the_ceiling_is_fine(self):
        async def go():
            hub, fake = await start()
            try:
                url = "http://example.test/" + "a" * (512 - len("http://example.test/"))
                r = await device(hub).request("GET", url)
                self.assertEqual(r.status, 200)
            finally:
                await hub.stop()
        run(go())

    def test_headers_too_long(self):
        self._refused(wire.RESET_LIMIT_EXCEEDED, headers="X-A: " + "v" * 1030)

    def test_body_too_long(self):
        self._refused(wire.RESET_LIMIT_EXCEEDED, "POST", body=b"x" * 8193)

    def test_only_the_six_methods(self):
        self._refused(wire.RESET_REJECTED, "OPTIONS")

    def test_only_http_and_https(self):
        self._refused(wire.RESET_REJECTED, url="ftp://example.test/a")

    def test_timeout_and_size_are_clamped(self):
        async def go():
            hub, fake = await start()
            try:
                d = device(hub)
                await d.request("GET", URL, max_bytes=1 << 20, timeout_s=200)
                self.assertEqual((fake.calls[0].timeout, fake.calls[0].max_bytes), (30, 32768))
            finally:
                await hub.stop()
        run(go())

    def test_the_answer_is_cut_to_the_size_the_app_asked_for(self):
        async def go():
            hub, _fake = await start(Fake(200, [("Content-Type", "text/plain")], b"0123456789" * 10))
            try:
                d = device(hub)
                r = await d.request("GET", URL, max_bytes=10)
                self.assertEqual(r.body, b"0123456789")
                self.assertTrue(r.truncated)
                r = await d.request("GET", URL, max_bytes=100)
                self.assertEqual(len(r.body), 100)
                self.assertFalse(r.truncated)
                self.assertEqual([e["outcome"] for e in hub.trace.events if e["ev"] == "borrow_http"], ["truncated", "ok"])
            finally:
                await hub.stop()
        run(go())

    def test_only_four_headers_come_back_and_not_more_than_512_bytes(self):
        async def go():
            hub, _fake = await start(Fake(200, [("Content-Type", "text/plain"), ("Set-Cookie", "a=b"), ("ETag", '"e"'), ("X-Secret", "s"),
                                                 ("Last-Modified", "Mon, 01 Jan 2024 00:00:00 GMT"), ("Content-Length", "5"),
                                                 ("Content-Type", "x" * 600)], b"hello"))
            try:
                r = await device(hub).request("GET", URL)
                names = [ln.split(":")[0] for ln in r.headers.decode().split("\r\n")]
                self.assertEqual(names, ["Content-Type", "ETag", "Last-Modified", "Content-Length", A.INFO.split(":")[0]])
                self.assertLessEqual(len(r.headers), 512 + 80)
            finally:
                await hub.stop()
        run(go())

    def test_hop_by_hop_and_proxy_headers_are_not_passed_on(self):
        async def go():
            hub, fake = await start()
            try:
                await device(hub).request("GET", URL, "Accept: text/html\r\nHost: evil\r\nConnection: upgrade\r\nX-Mine: 1")
                self.assertEqual(fake.calls[0].headers, [("Accept", "text/html"), ("X-Mine", "1")])
            finally:
                await hub.stop()
        run(go())


class Upstream(unittest.TestCase):
    def _fails(self, kind, expect, **kw):
        async def go():
            hub, _fake = await start(Fake(error=kind))
            try:
                with self.assertRaises(Refused) as c:
                    await device(hub).request("GET", URL, **kw)
                self.assertEqual(c.exception.reason, expect)
            finally:
                await hub.stop()
        run(go())

    def test_each_failure_has_its_reset(self):
        self._fails("no_network", wire.RESET_NO_NETWORK)
        self._fails("failed", wire.RESET_UPSTREAM_FAILED)
        self._fails("timeout", wire.RESET_UPSTREAM_TIMEOUT)
        self._fails("rejected", wire.RESET_REJECTED)

    def test_a_slow_upstream_hits_the_timeout(self):
        async def go():
            hub, _fake = await start(Fake(delay=5.0))
            try:
                with self.assertRaises(Refused) as c:
                    await device(hub).request("GET", URL, timeout_s=1)
                self.assertEqual(c.exception.reason, wire.RESET_UPSTREAM_TIMEOUT)
            finally:
                await hub.stop()
        run(go())

    def test_a_blocking_fetch_does_not_stop_the_hub(self):
        import time

        def slow(req):
            time.sleep(0.3)
            return B.UpstreamResult(200, [], b"slow")

        async def go():
            hub, _ = await start(slow)
            try:
                a, b = device(hub), device(hub, "metalio-2", KEY2)
                ra, rb = await asyncio.gather(a.request("GET", URL), b.request("GET", URL))
                self.assertEqual((ra.body, rb.body), (b"slow", b"slow"))
            finally:
                await hub.stop()
        run(go())

    def test_not_an_http_status_is_a_failure(self):
        async def go():
            hub, _ = await start(Fake(status=42))
            try:
                with self.assertRaises(Refused) as c:
                    await device(hub).request("GET", URL)
                self.assertEqual(c.exception.reason, wire.RESET_UPSTREAM_FAILED)
            finally:
                await hub.stop()
        run(go())


class Targets(unittest.TestCase):
    def test_the_hubs_own_machine_and_link_local_are_never_fetched(self):
        async def go():
            hub, fake = await start()
            try:
                for url in ("http://127.0.0.1/a", "http://127.1.2.3:8080/a", "http://localhost/a", "http://x.localhost/a", "http://[::1]/a",
                            "http://0.0.0.0/a", "http://169.254.169.254/latest", "http://[fe80::1]/a", "http://[::ffff:127.0.0.1]/a"):
                    with self.assertRaises(Refused, msg=url) as c:
                        await device(hub).request("GET", url)
                    self.assertEqual(c.exception.reason, wire.RESET_REJECTED, url)
                self.assertEqual(fake.calls, [])
                r = await device(hub).request("GET", "http://192.0.2.20/a")           # a LAN address is fine: the Wi-Fi route reaches it too
                self.assertEqual(r.status, 200)
            finally:
                await hub.stop()
        run(go())

    def test_the_default_fetch_refuses_where_a_name_leads(self):
        req = B.UpstreamRequest("GET", "http://rebind.test/", [], b"", 3, 100)
        with mock.patch("hub.borrowhttp.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]):
            with self.assertRaises(B.UpstreamError) as c:
                B.default_upstream(req)
        self.assertEqual(c.exception.kind, "rejected")
        with mock.patch("hub.borrowhttp.socket.getaddrinfo", side_effect=socket.gaierror):
            with self.assertRaises(B.UpstreamError) as c:
                B.default_upstream(req)
        self.assertEqual(c.exception.kind, "no_network")

    def test_the_default_fetch_refuses_a_local_server_and_a_redirect_to_one(self):
        # a local HTTP server that redirects to itself: neither the direct URL nor the redirect target is fetched
        async def go():
            hits = []

            async def handle(r, w):
                hits.append(1)
                await r.readuntil(b"\r\n\r\n")
                w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                await w.drain()
                w.close()
            srv = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            try:
                req = B.UpstreamRequest("GET", "http://127.0.0.1:%d/" % port, [], b"", 3, 100)
                with self.assertRaises(B.UpstreamError) as c:
                    await asyncio.to_thread(B.default_upstream, req)
                self.assertEqual(c.exception.kind, "rejected")
                self.assertEqual(hits, [])
            finally:
                srv.close()
        run(go())

    def test_check_target_and_addresses(self):
        for ip in ("127.0.0.1", "0.0.0.0", "::1", "::", "169.254.1.1", "fe80::1", "::ffff:127.0.0.1", "garbage"):
            self.assertTrue(B.forbidden_address(ip), ip)
        for ip in ("192.0.2.2", "198.51.100.1", "203.0.113.1", "2001:db8::1"):
            self.assertFalse(B.forbidden_address(ip), ip)
        self.assertEqual(B.check_target("https://Example.TEST:8443/x"), ("https", "example.test", 8443))


class Secrets(unittest.TestCase):
    def test_the_trace_holds_no_key_nonce_proof_url_path_or_body(self):
        async def go():
            hub, _fake = await start()
            try:
                d = device(hub)
                await d.request("POST", URL, "Authorization: Bearer top-secret-token", b"private-body")
                nonces = [d.nonce.hex()] if d.nonce else []
                text = json.dumps(hub.trace.events)
                for secret in (KEY.hex(), "secret-path", "top-secret-token", "private-body", "proof", *nonces):
                    self.assertNotIn(secret, text)
                self.assertIn("example.test", text)
            finally:
                await hub.stop()
        run(go())

    def test_a_refusal_is_traced_with_a_reason_and_nothing_else(self):
        async def go():
            hub, _fake = await start()
            try:
                with self.assertRaises(Refused):
                    await device(hub, net="deny").request("GET", URL)
                (e,) = [e for e in hub.trace.events if e["ev"] == "borrow_http_refused"]
                self.assertEqual((e["node"], e["app"]), ("metalio-1", "brief"))
                self.assertIn("app permission", e["reason"])
                self.assertNotIn(KEY.hex(), json.dumps(hub.trace.events))
            finally:
                await hub.stop()
        run(go())


class Concurrency(unittest.TestCase):
    def test_two_nodes_at_once(self):
        async def go():
            hub, fake = await start(Fake(delay=0.05))
            try:
                ds = [device(hub), device(hub, "metalio-2", KEY2)] * 3
                ds = [device(hub, d.name, d.key) for d in ds]               # six clients (a client keeps one nonce, so one request at a time)
                rs = await asyncio.gather(*[d.request("GET", URL + str(i)) for i, d in enumerate(ds)])
                self.assertTrue(all(r.status == 200 for r in rs))
                self.assertEqual(len(fake.calls), 6)
                nodes = sorted(e["node"] for e in hub.trace.events if e["ev"] == "borrow_http")
                self.assertEqual(nodes, ["metalio-1"] * 3 + ["metalio-2"] * 3)
            finally:
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
