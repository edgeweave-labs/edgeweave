"""Fetching from a link: whoever answers there decides how fast and what. The whole fetch has one time limit, the answer does not say how a stranger's port behaved, and long crash texts
take a time that grows with their length."""
import socket
import threading
import time
import unittest
from unittest import mock

from cli import fetch, modelfetch
from contract.boardlib import LibraryError
from hub import crashdecode


class Slow:
    """A server that sends `head`, and then one byte every `every` seconds for as long as somebody listens."""

    def __init__(self, head, every=0.05):
        self.head, self.every, self.stop = head, every, threading.Event()
        self.s = socket.create_server(("127.0.0.1", 0))
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.stop.is_set():
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            with c:
                try:
                    c.recv(4096)
                    c.sendall(self.head)
                    while not self.stop.wait(self.every):
                        c.sendall(b"x")
                except OSError:
                    pass

    def close(self):
        self.stop.set()
        self.s.close()


class TimeTests(unittest.TestCase):
    def test_one_limit_for_all_of_it(self):
        heads = {"a body that never ends": b"HTTP/1.1 200 OK\r\n\r\n", "headers that never end": b"HTTP/1.1 200 OK\r\nX-Slow: ", "nothing but a trickle": b""}
        for what, head in heads.items():
            srv = Slow(head)
            self.addCleanup(srv.close)
            there = lambda url, resolve=None: ("127.0.0.1", srv.port, ["127.0.0.1"])           # noqa: E731,B023  the checks of the address are not what is tested
            with mock.patch.object(fetch, "TOTAL", 0.5, create=True), mock.patch.object(fetch, "check_url", there):
                for call, error in ((lambda: modelfetch.fetch_text("http://example.com/m.toml"), LibraryError), (lambda: fetch.download("http://example.com/p.png"), fetch.FetchError)):
                    with self.subTest(what):
                        got = []

                        def work():
                            try:
                                got.append(call())                                          # noqa: B023
                            except error as e:                                              # noqa: B023
                                got.append(e)
                        t = threading.Thread(target=work, daemon=True)
                        t0 = time.monotonic()
                        t.start()
                        t.join(15)
                        self.assertFalse(t.is_alive(), "still reading after %.0f s" % (time.monotonic() - t0))
                        self.assertIsInstance(got[0], error)


class AddressTests(unittest.TestCase):
    def test_only_the_ports_of_web_servers(self):
        for port in (22, 25, 6379, 65535):
            with self.assertRaises(fetch.FetchError):
                fetch.check_url("http://example.com:%d/" % port, resolve=lambda h: ["93.184.215.14"])
        for url, port in (("http://example.com/", 80), ("https://example.com/", 443), ("https://example.com:8443/", 8443)):
            self.assertEqual(fetch.check_url(url, resolve=lambda h: ["93.184.215.14"])[1], port)

    def test_an_address_of_this_computer_is_internal_whatever_it_looks_like(self):
        with mock.patch.object(fetch, "_internal", lambda ip: False):                        # as a public address of this computer would be judged
            with self.assertRaises(fetch.FetchError):
                fetch.check_url("http://127.0.0.1/")
            self.assertEqual(fetch.check_url("http://93.184.215.14/")[2], ["93.184.215.14"])

    def test_the_answer_does_not_tell_how_a_port_behaved(self):
        said = set()
        for e in (ConnectionRefusedError(111, "refused"), TimeoutError("timed out"), OSError(113, "No route to host")):
            def getter(*a):
                raise e                                                                     # noqa: B023
            with self.assertRaises(LibraryError) as cm:
                modelfetch.fetch_text("http://example.com/", check=lambda u: ("example.com", 80, ["93.184.215.14"]), getter=getter)
            self.assertEqual(cm.exception.code, "url_failed")
            said.add(cm.exception.params["detail"])
        self.assertEqual(len(said), 1)

    def test_a_path_that_is_not_ascii_is_asked_for(self):
        asked = []

        class Conn(fetch._PinnedHTTP):
            def request(self, method, target, **kw):
                target.encode("ascii")
                asked.append(target)
                raise ConnectionRefusedError()
        with mock.patch.object(fetch, "_PinnedHTTP", Conn), self.assertRaises(LibraryError):
            modelfetch.fetch_text("http://example.com/模型 a%20b.toml?q=字&x=1", check=lambda u: ("example.com", 80, ["93.184.215.14"]))
        self.assertEqual(asked, ["/%E6%A8%A1%E5%9E%8B%20a%20b.toml?q=%E5%AD%97&x=1"])


class CrashTextTests(unittest.TestCase):
    def test_what_somebody_types_or_a_site_answers_is_read_once(self):
        from hostnode import photoweb
        from vibe import engine
        n = 50_000
        for what, f in {"back": lambda: engine.PREV_RE.match("undo" + " " * n + "x"), "version": lambda: engine.VER_RE.match("回到第1版" + " " * n + "x"),
                        "number": lambda: engine.VER_RE.match("回到第%s版" % ("9" * n)), "tag": lambda: photoweb._TAG.search("<" * n)}.items():
            t0 = time.process_time()
            self.assertIsNone(f(), what)
            self.assertLess(time.process_time() - t0, 0.5, what)                             # of the processor; with the square it is 1 to 15
        for text, prev, version in (("undo", True, None), (" 上一版 。 ", True, None), ("回上一版!", True, None), ("回到第 12 版 .", False, "12"), ("上一版 x", False, None)):
            m = engine.VER_RE.match(text)
            self.assertEqual((bool(engine.PREV_RE.match(text)), m and m.group(1)), (prev, version), text)
        self.assertEqual(photoweb._TAG.sub("", 'a <b class="x">c</b>'), "a c")

    def test_the_work_grows_with_the_length_and_not_with_its_square(self):
        text = "Guru Meditation Error: x\nBacktrace: " + " ".join("0x%08x:0x3fc00000" % (0x42000000 + i) for i in range(40_000)) + "\n"
        t0 = time.process_time()
        addrs = crashdecode.addresses(crashdecode.parse_idf_panic(text))
        self.assertLess(time.process_time() - t0, 2)                                         # of the processor; with the square it is 10
        self.assertEqual(addrs, ["0x%08x" % (0x42000000 + i) for i in range(crashdecode.MAX_ADDRS)])
        self.assertEqual(crashdecode.addresses({"pc": "0x1", "bt": ["0x1", "0x0", "0x2", "0x1"]}), ["0x00000001", "0x00000002"])


if __name__ == "__main__":
    unittest.main()
