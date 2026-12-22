"""Getting a file from a link, and `weave fetch`, which puts a picture from the web into <app>/assets/.

`download` is the one place of the platform that gets a file from an address that somebody typed or a page named: pictures (here), model files (cli/modelfetch.py) and documents for the model
research (boardai/prefetch.py). The address check, the size and time limits and the words of its errors are all in it; a caller says how much and how long (tests/test_fetch_limits.py keeps it
the only one). check_url is the one owner of the list of internal addresses (the guards of the agents call it directly).

Defences of `weave fetch`: only http/https, no internal network (including the resolution and every redirect), only content that really is svg/png/jpg/webp, 2 MB per file, written only
into <app>/assets/.
"""
import http.client
import ipaddress
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import namedtuple
from pathlib import Path

from cli.lang import T
from i18n import Tr, Worded, cli_lang, text

MAX_BYTES = 2 * 1024 * 1024      # a picture
MAX_REDIRECTS = 3
TIMEOUT = 15                     # seconds for one step (connect, one read)
TOTAL = 30                       # seconds for the whole download, when the caller does not say
PORTS = (80, 443, 8080, 8443)    # where web servers are: anything else is not a link to a picture or a file but a way to try the ports of a stranger
USER_AGENT = "weave-fetch/1.0"
_NET100 = ipaddress.ip_network((ipaddress.IPv4Address(bytes((100, 64, 0, 0))), 10))      # shared address space (carrier-grade NAT, tailnets)


Got = namedtuple("Got", "data type")          # the bytes and the content type that the server names (lower case)


class FetchError(Worded):
    """Why a file was not taken. `why` is a message that a surface writes in the language of its reader (i18n.text); str() is the one of the command line."""

    def __init__(self, key, /, **params):
        super().__init__(key)
        self.why = Tr(key, **params)

    def __str__(self):
        return text(self.why, cli_lang())


class Refused(FetchError):
    """The address is not one to ask."""


class TooBig(FetchError):
    pass


def _size(n):
    return "%d MB" % (n >> 20) if n >= 1 << 20 else "%d KB" % (n >> 10)


def _default_resolve(host):
    return list(dict.fromkeys(ai[4][0] for ai in socket.getaddrinfo(host, None)))


def _internal(ip):
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return True
    if ip.version == 6 and ip.sixtofour is not None and _internal(ip.sixtofour):
        return True
    return (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_unspecified
            or ip.is_reserved or (ip.version == 4 and ip in _NET100))


def _own(ip):
    """Whether this computer has the address, also when it is a public one: a socket can only be bound to such an address."""
    try:
        with socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((str(ip), 0))
            return True
    except OSError:                              # not one of its addresses, or it has none of this kind (a kernel without IPv6)
        return False


def check_url(url, resolve=None):
    """Returns (host, port, [ip, ...]) when the URL passes; otherwise raises Refused. A name that has no address and one that has an internal address read the same: which names the internal
    network has is not told to whoever typed the link."""
    try:
        u = urllib.parse.urlsplit(url or "")
        host, port = u.hostname, u.port
    except ValueError:
        raise Refused("cli.fetch.err.bad_url") from None
    if u.scheme not in ("http", "https"):
        raise Refused("cli.fetch.err.scheme")
    if not host:
        raise Refused("cli.fetch.err.no_host")
    port = port or (443 if u.scheme == "https" else 80)
    h = host.lower().rstrip(".")
    if h == "localhost" or h.endswith(".localhost"):
        raise Refused("cli.fetch.err.internal", host=host)
    try:
        addrs, why = [str(ipaddress.ip_address(h.split("%")[0]))], "cli.fetch.err.internal"
    except ValueError:
        why = "cli.fetch.err.no_public"
        try:
            addrs = list((resolve or _default_resolve)(host))
        except Exception:  # noqa: BLE001  whatever the resolver says, there is no address
            addrs = []
    try:
        ips = [ipaddress.ip_address(str(a).split("%")[0]) for a in addrs]
    except ValueError:
        ips = []
    if not ips or any(_internal(ip) or _own(ip) for ip in ips):
        raise Refused(why, host=host)
    if port not in PORTS:
        raise Refused("cli.fetch.err.port", port=port, ports=", ".join(map(str, PORTS)))
    return host, port, addrs


def _check_out(out):
    p = Path(os.path.realpath(os.path.abspath(os.path.expanduser(str(out)))))
    if p.parent.name != "assets" or not (p.parent.parent / "app.toml").is_file():
        raise FetchError("cli.fetch.err.out_dir", out=out)
    if not p.name or p.name.startswith(".") or p.name == "SOURCES.md":
        raise FetchError("cli.fetch.err.file_name", name=p.name)
    return p


def _sniff(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    head = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if head[:1] == b"<":
        low = data.lower()
        if b"<!doctype" in low or b"<!entity" in low:
            raise FetchError("cli.fetch.err.svg_dtd")
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            return None
        if root.tag.rpartition("}")[2].lower() != "svg":
            return None
        for el in root.iter():
            if el.tag.rpartition("}")[2].lower() in ("script", "foreignobject"):
                raise FetchError("cli.fetch.err.svg_script")
            for k in el.attrib:
                if k.rpartition("}")[2].lower().startswith("on"):
                    raise FetchError("cli.fetch.err.svg_event", name=k)
        return "svg"
    return None


def save_image(data, out, source):
    """Check the content and the path, write atomically and add a line to SOURCES.md. Returns the real path."""
    path = _check_out(out)
    if len(data) > MAX_BYTES:
        raise TooBig("cli.fetch.err.too_big", limit=_size(MAX_BYTES))
    kind = _sniff(data)
    if kind is None:
        raise FetchError("cli.fetch.err.not_image")
    ext = path.suffix.lower().lstrip(".")
    ext = {"jpeg": "jpg"}.get(ext, ext)
    if ext != kind:
        raise FetchError("cli.fetch.err.ext_mismatch", ext=ext or Tr("cli.fetch.err.no_ext"), kind=kind)
    if not path.parent.is_dir():
        raise FetchError("cli.fetch.err.no_folder", path=path.parent)
    fd, tmp = tempfile.mkstemp(prefix=".fetch-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    clean = " ".join(str(source).split())
    with open(path.parent / "SOURCES.md", "a", encoding="utf-8") as f:
        f.write("- %s — %s\n" % (path.name, clean))
    return path


class Limit:
    """The time that one download may take, with all its redirects. A server that sends a byte now and then keeps every single read alive, the headers too, so the socket is shut when the time is
    over: whoever reads from it gets an error or a short answer, and `over` says why. `with Limit(seconds) as limit:` around the whole download."""

    def __init__(self, seconds):
        self.over, self._sock, self._timer = False, None, threading.Timer(seconds, self._cut)
        self._end = time.monotonic() + seconds
        self._timer.daemon = True

    def __enter__(self):
        self._timer.start()
        return self

    def __exit__(self, *exc):
        self._timer.cancel()

    def step(self):
        """Seconds that the next step (connect, one read) may take."""
        return max(0.05, min(TIMEOUT, self._end - time.monotonic()))

    def hold(self, sock):
        self._sock = sock
        if self.over:
            self._cut()

    def _cut(self):
        self.over = True
        if self._sock is not None:
            try:
                socket.socket.shutdown(self._sock, socket.SHUT_RDWR)
            except OSError:                          # closed already
                pass


def _reach(addrs, port, limit):
    """A connection to the first of the checked addresses that takes one (a name can have an IPv6 address that this computer cannot use)."""
    for i, ip in enumerate(addrs):
        try:
            sock = socket.create_connection((ip, port), limit.step())
            sock.settimeout(TIMEOUT)
            return sock
        except OSError:
            if limit.over or i == len(addrs) - 1:
                raise


class _PinnedHTTP(http.client.HTTPConnection):
    """Connects only to the addresses already checked (between the check and the connection DNS may change)."""

    def __init__(self, host, port, addrs, limit):
        super().__init__(host, port)
        self._addrs, self._limit = addrs, limit

    def connect(self):
        self.sock = _reach(self._addrs, self.port, self._limit)
        self._limit.hold(self.sock)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, addrs, limit):
        super().__init__(host, port, context=ssl.create_default_context())
        self._addrs, self._limit = addrs, limit

    def connect(self):
        sock = _reach(self._addrs, self.port, self._limit)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
        self._limit.hold(self.sock)
        self.sock.do_handshake()


def _get(url, host, port, addrs, limit, accept):
    u = urllib.parse.urlsplit(url)
    conn = (_PinnedHTTPS if u.scheme == "https" else _PinnedHTTP)(host, port, addrs, limit)
    target = urllib.parse.quote((u.path or "/") + ("?" + u.query if u.query else ""), safe="%/:=&?~#+!$,;'@()*[]")
    try:
        conn.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": accept, "Connection": "close"})
        return conn, conn.getresponse()
    except BaseException:
        conn.close()
        raise


def download(url, max_bytes=None, seconds=None, accept="image/*"):
    """The file behind an http(s) link as Got(data, type), or a FetchError with the reason (Refused: the address was not asked; TooBig). Public addresses only, checked again at every redirect (at
    most MAX_REDIRECTS); at most `max_bytes`, in at most `seconds` for all of it. One sentence says that no usable answer came: a port that is closed, one that is silent and one that speaks something
    else are not told apart."""
    max_bytes, seconds = MAX_BYTES if max_bytes is None else max_bytes, TOTAL if seconds is None else seconds
    cur = url
    with Limit(seconds) as limit:
        for _ in range(MAX_REDIRECTS + 1):
            host, port, addrs = check_url(cur)
            try:
                conn, resp = _get(cur, host, port, addrs, limit, accept)
            except (OSError, http.client.HTTPException, ValueError):
                raise FetchError("cli.fetch.err.no_answer") from None
            try:
                if resp.status in (301, 302, 303, 307, 308):
                    loc = resp.getheader("Location")
                    if not loc:
                        raise FetchError("cli.fetch.err.no_location")
                    cur = urllib.parse.urljoin(cur, loc)
                    continue
                if resp.status != 200:
                    raise FetchError("cli.fetch.err.http", status=resp.status)
                cl = resp.getheader("Content-Length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    raise TooBig("cli.fetch.err.too_big", limit=_size(max_bytes))
                data = resp.read(max_bytes + 1)
                if limit.over:
                    raise FetchError("cli.fetch.err.slow", seconds="%g" % seconds)
                if len(data) > max_bytes:
                    raise TooBig("cli.fetch.err.too_big", limit=_size(max_bytes))
                return Got(data, (resp.getheader("Content-Type") or "").lower())
            except (OSError, http.client.HTTPException):
                raise FetchError("cli.fetch.err.slow", seconds="%g" % seconds) if limit.over else FetchError("cli.fetch.err.interrupted") from None
            finally:
                conn.close()
    raise FetchError("cli.fetch.err.redirects", n=MAX_REDIRECTS)


def add_parser(sub):
    p = sub.add_parser("fetch", help=T("cli.fetch.help"))
    p.add_argument("url", help=T("cli.fetch.url"))
    p.add_argument("-o", "--out", required=True, metavar=T("cli.fetch.meta_out"), help=T("cli.fetch.out"))
    return p


def run(a):
    try:
        _check_out(a.out)
        data = download(a.url).data
        path = save_image(data, a.out, a.url)
    except FetchError as e:
        print(T("cli.fetch.failed", err=e), file=sys.stderr)
        return 1
    print(T("cli.fetch.saved", path=path, n=len(data), url=a.url))
    return 0
