"""Fetching from a link: whoever answers there decides how fast and what. One function does it for everybody (cli/fetch.py `download`): the whole fetch has one time limit, the answer does not
say how a stranger's port behaved, and no other place of the platform opens a connection to get a file. Long crash texts take a time that grows with their length."""
import errno
import re
import socket
import threading
import time
import unittest
from unittest import mock

from boardai import prefetch
from cli import fetch, modelfetch
from contract.boardlib import LibraryError
from hub import crashdecode
from i18n import boardtext
from tests.support import ROOT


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
            with mock.patch.object(fetch, "TOTAL", 0.5), mock.patch.object(prefetch, "DOCUMENT", 0.5, create=True), mock.patch.object(fetch, "check_url", there):
                for name, call in {"a model": lambda: modelfetch.fetch_text("http://example.com/m.toml"), "a picture": lambda: fetch.download("http://example.com/p.png"),
                                   "a page": lambda: prefetch.prefetch(["http://example.com/wiki"]), "a document": lambda: prefetch.prefetch(["http://example.com/x.pdf"])}.items():
                    with self.subTest(what, of=name):
                        got = []

                        def work():
                            try:
                                got.append(call())                                          # noqa: B023
                            except (LibraryError, fetch.FetchError) as e:
                                got.append(e)                                               # noqa: B023
                        t = threading.Thread(target=work, daemon=True)
                        t0 = time.monotonic()
                        t.start()
                        t.join(5)
                        self.assertFalse(t.is_alive(), "still reading after %.0f s" % (time.monotonic() - t0))
                        self.assertTrue(got[0] == [] or isinstance(got[0], (LibraryError, fetch.FetchError)), got)

    def test_all_documents_of_one_request_have_a_limit_too(self):
        now, asked = [0.0], []

        def slow(url, max_bytes, seconds, accept):
            asked.append((url, seconds))
            now[0] += seconds
            raise fetch.FetchError("cli.fetch.err.no_answer")
        with mock.patch.object(fetch, "download", slow), mock.patch.object(prefetch.time, "monotonic", lambda: now[0]):
            self.assertEqual(prefetch.prefetch(["https://example.com/%d.pdf" % i for i in range(12)]), [])
        self.assertEqual(now[0], prefetch.ALL)
        self.assertLess(len(asked), 12)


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

    def test_a_computer_without_ipv6_uses_the_other_address(self):
        """The kernel can lack IPv6 and the name server still answers with such addresses."""
        real = socket.socket

        def without(family=-1, *a, **kw):
            if family == socket.AF_INET6:
                raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
            return real(family, *a, **kw)
        srv = Slow(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        self.addCleanup(srv.close)
        with mock.patch.object(socket, "socket", without), mock.patch.object(fetch, "_internal", lambda ip: False):
            addrs = ["2606:50c0:8000::154", "185.199.108.133"]
            self.assertEqual(fetch.check_url("https://example.com/", resolve=lambda h: addrs)[2], addrs)
            with mock.patch.object(fetch, "check_url", lambda url, resolve=None: ("example.com", srv.port, ["2606:50c0:8000::154", "127.0.0.1"])):
                self.assertEqual(modelfetch.fetch_text("http://example.com/m.toml"), "ok")

    def test_a_refused_address_says_what_is_wrong_with_it(self):
        """In the language of the reader, not in the one of the program."""
        for url, en, zh in (("https://93.184.215.14:3000/me/board/raw/board.toml", "3000", "3000"), ("http://127.0.0.1/x.toml", "nternal", "內網"), ("ftp://example.com/x.toml", "http/https", "http/https")):
            with self.assertRaises(LibraryError) as cm:
                modelfetch.fetch_text(url)
            self.assertEqual(cm.exception.code, "url_refused")
            for lang, word in (("en", en), ("zh-TW", zh)):
                said = boardtext.error_dict(cm.exception, lang)["message"]
                self.assertIn(word, said)
                self.assertEqual(bool(re.search("[一-鿿]", said)), lang == "zh-TW", said)

    def test_the_answer_does_not_tell_how_a_port_behaved(self):
        said = set()
        for e in (ConnectionRefusedError(111, "refused"), TimeoutError("timed out"), OSError(113, "No route to host")):
            for call, error in ((modelfetch.fetch_text, LibraryError), (fetch.download, fetch.FetchError)):
                with mock.patch.object(socket, "create_connection", side_effect=e), self.assertRaises(error) as cm:
                    call("http://93.184.215.14/")
                said.add(str(cm.exception.params["detail"]) if error is LibraryError else repr(cm.exception.why))
        self.assertEqual(len(said), 1, said)

    def test_a_name_without_an_address_and_one_of_the_internal_network_read_the_same(self):
        said = set()
        for resolve in (lambda h: [], lambda h: ["127.0.0.1"], lambda h: (_ for _ in ()).throw(OSError("no such host"))):
            with self.assertRaises(fetch.FetchError) as cm:
                fetch.check_url("http://nas.example.com/", resolve=resolve)
            said.add(str(cm.exception))
        self.assertEqual(len(said), 1, said)

    def test_a_path_that_is_not_ascii_is_asked_for(self):
        asked = []

        class Conn(fetch._PinnedHTTP):
            def request(self, method, target, **kw):
                target.encode("ascii")
                asked.append(target)
                raise ConnectionRefusedError()
        with mock.patch.object(fetch, "_PinnedHTTP", Conn), self.assertRaises(LibraryError):
            modelfetch.fetch_text("http://93.184.215.14/模型 a%20b.toml?q=字&x=1")
        self.assertEqual(asked, ["/%E6%A8%A1%E5%9E%8B%20a%20b.toml?q=%E5%AD%97&x=1"])


class OnePlaceTests(unittest.TestCase):
    """The address check, the limits and the words of a download are worth something only when nobody downloads without them. Three copies of the loop were here once, and a change of one broke
    another. A file that talks to a service of its own is named here with the reason."""
    SOURCES = ("hub", "plugins", "hostnode", "vibe", "cli", "workbench", "boardai", "i18n", "link", "bin")
    OPENS = re.compile(r"""\burllib\.request\b|\bhttp\.client\.HTTPS?Connection\b|\bcreate_connection\(|\bopen_connection\(|\.connect(?:_ex)?\(\(|\bimport\s+(?:requests|httpx|aiohttp|urllib3|ftplib)\b|["'](?:curl|wget)["']|_PinnedHTTP""")
    DOWNLOAD = "cli/fetch.py"
    SERVICES = {"hub/client.py": "the Hub", "link/ble_bridge.py": "the Hub", "hostnode/wsclient.py": "the owner's Home Assistant (WebSocket)", "hostnode/ha.py": "the owner's Home Assistant",
                "hub/launcher.py": "a launcher device of the owner", "hub/borrowhttp.py": "requests of a device through the Hub, with rules of their own",
                "hostnode/photoweb.py": "the picture service of Wikimedia, two hosts, with the pauses it asks for",
                "cli/hubfile.py": "this computer's Hub (a localhost liveness probe before trusting a Hub file, never a download)"}

    def test_only_one_file_opens_a_connection_to_download(self):
        found = set()
        for d in self.SOURCES:
            for p in sorted((ROOT / d).rglob("*")):
                if p.is_file() and p.suffix in (".py", "") and "__pycache__" not in p.parts and self.OPENS.search(p.read_text(encoding="utf-8", errors="replace")):
                    found.add(str(p.relative_to(ROOT)))
        self.assertEqual(sorted(found - set(self.SERVICES)), [self.DOWNLOAD], "to get a file from a link, call cli.fetch.download")
        self.assertEqual(sorted(set(self.SERVICES) - found), [], "opens no connection any more: take it off the list")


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
