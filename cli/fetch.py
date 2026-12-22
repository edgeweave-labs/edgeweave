"""weave fetch: fetch a picture from the web into <app>/assets/.

Defences: only http/https, no internal network (including the resolution and every redirect), only content that really is svg/png/jpg/webp,
2 MB per file, written only into <app>/assets/.
check_url is the one owner of the list of internal addresses (the vibe guard calls it directly).
"""
import http.client
import ipaddress
import os
import socket
import ssl
import sys
import tempfile
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from cli.lang import T

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = 15                     # seconds for one step (connect, one read)
TOTAL = 30                       # seconds for the whole fetch
PORTS = (80, 443, 8080, 8443)    # where web servers are: anything else is not a link to a picture or a file but a way to try the ports of a stranger
USER_AGENT = "weave-fetch/1.0"
_NET100 = ipaddress.ip_network((ipaddress.IPv4Address(bytes((100, 64, 0, 0))), 10))      # shared address space (carrier-grade NAT, tailnets)


class FetchError(Exception):
    pass


def _default_resolve(host):
    return [ai[4][0] for ai in socket.getaddrinfo(host, None)]


def _internal(ip):
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return True
    if ip.version == 6 and ip.sixtofour is not None and _internal(ip.sixtofour):
        return True
    return (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_unspecified
            or ip.is_reserved or (ip.version == 4 and ip in _NET100))


def _own(ip):
    """Whether this computer has the address, also when it is a public one: a socket can only be bound to such an address."""
    with socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.bind((str(ip), 0))
            return True
        except OSError:
            return False


def check_url(url, resolve=None):
    """Returns (host, port, [ip, ...]) when the URL passes; otherwise raises FetchError."""
    try:
        u = urllib.parse.urlsplit(url or "")
        host, port = u.hostname, u.port
    except ValueError:
        raise FetchError(T("cli.fetch.err.bad_url"))
    if u.scheme not in ("http", "https"):
        raise FetchError(T("cli.fetch.err.scheme"))
    if not host:
        raise FetchError(T("cli.fetch.err.no_host"))
    port = port or (443 if u.scheme == "https" else 80)
    h = host.lower().rstrip(".")
    if h == "localhost" or h.endswith(".localhost"):
        raise FetchError(T("cli.fetch.err.internal", host=host))
    try:
        addrs = [str(ipaddress.ip_address(h.split("%")[0]))]
    except ValueError:
        try:
            addrs = list((resolve or _default_resolve)(host))
        except Exception as e:  # noqa: BLE001
            raise FetchError(T("cli.fetch.err.resolve", host=host, err=e))
    if not addrs:
        raise FetchError(T("cli.fetch.err.resolve_none", host=host))
    for a in addrs:
        try:
            ip = ipaddress.ip_address(str(a).split("%")[0])
        except ValueError:
            raise FetchError(T("cli.fetch.err.bad_resolution", host=host, ip=a))
        if _internal(ip) or _own(ip):
            raise FetchError(T("cli.fetch.err.internal_ip", host=host, ip=a))
    if port not in PORTS:
        raise FetchError(T("cli.fetch.err.port", port=port, ports=", ".join(map(str, PORTS))))
    return host, port, addrs


def _check_out(out):
    p = Path(os.path.realpath(os.path.abspath(os.path.expanduser(str(out)))))
    if p.parent.name != "assets" or not (p.parent.parent / "app.toml").is_file():
        raise FetchError(T("cli.fetch.err.out_dir", out=out))
    if not p.name or p.name.startswith(".") or p.name == "SOURCES.md":
        raise FetchError(T("cli.fetch.err.file_name", name=p.name))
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
            raise FetchError(T("cli.fetch.err.svg_dtd"))
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            return None
        if root.tag.rpartition("}")[2].lower() != "svg":
            return None
        for el in root.iter():
            if el.tag.rpartition("}")[2].lower() in ("script", "foreignobject"):
                raise FetchError(T("cli.fetch.err.svg_script"))
            for k in el.attrib:
                if k.rpartition("}")[2].lower().startswith("on"):
                    raise FetchError(T("cli.fetch.err.svg_event", name=k))
        return "svg"
    return None


def save_image(data, out, source):
    """Check the content and the path, write atomically and add a line to SOURCES.md. Returns the real path."""
    path = _check_out(out)
    if len(data) > MAX_BYTES:
        raise FetchError(T("cli.fetch.err.too_big"))
    kind = _sniff(data)
    if kind is None:
        raise FetchError(T("cli.fetch.err.not_image"))
    ext = path.suffix.lower().lstrip(".")
    ext = {"jpeg": "jpg"}.get(ext, ext)
    if ext != kind:
        raise FetchError(T("cli.fetch.err.ext_mismatch", ext=ext or T("cli.fetch.err.no_ext"), kind=kind))
    if not path.parent.is_dir():
        raise FetchError(T("cli.fetch.err.no_folder", path=path.parent))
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
    """The time that one fetch may take, with all its redirects. A server that sends a byte now and then keeps every single read alive, the headers too, so the socket is shut when the time is
    over: whoever reads from it gets an error or a short answer, and `over` says why. `with Limit() as limit:` around the whole fetch."""

    def __init__(self):
        self.over, self._sock, self._timer = False, None, threading.Timer(TOTAL, self._cut)
        self._timer.daemon = True

    def __enter__(self):
        self._timer.start()
        return self

    def __exit__(self, *exc):
        self._timer.cancel()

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


class _PinnedHTTP(http.client.HTTPConnection):
    """Connects only to the address already checked (between the check and the connection DNS may change)."""

    def __init__(self, host, port, ip, limit, **kw):
        super().__init__(host, port, **kw)
        self._ip, self._limit = ip, limit

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)
        self._limit.hold(self.sock)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, limit, **kw):
        super().__init__(host, port, context=ssl.create_default_context(), **kw)
        self._ip, self._limit = ip, limit

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
        self._limit.hold(self.sock)
        self.sock.do_handshake()


def _get(url, host, port, ip, limit):
    u = urllib.parse.urlsplit(url)
    cls = _PinnedHTTPS if u.scheme == "https" else _PinnedHTTP
    conn = cls(host, port, ip, limit, timeout=TIMEOUT)
    target = urllib.parse.quote((u.path or "/") + ("?" + u.query if u.query else ""), safe="%/:=&?~#+!$,;'@()*[]")
    try:
        conn.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": "image/*", "Connection": "close"})
        return conn, conn.getresponse()
    except BaseException:
        conn.close()
        raise


def download(url, resolve=None):
    """Download the picture bytes; redirects are handled here (every hop is checked again, at most 3 hops) and it stops at once beyond MAX_BYTES or after TOTAL seconds."""
    with Limit() as limit:
        return _download(url, resolve, limit)


def _download(url, resolve, limit):
    cur = url
    for _ in range(MAX_REDIRECTS + 1):
        host, port, addrs = check_url(cur, resolve)
        try:
            conn, resp = _get(cur, host, port, addrs[0], limit)
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise FetchError(T("cli.fetch.err.connect", err="timeout" if limit.over else e))
        try:
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc:
                    raise FetchError(T("cli.fetch.err.no_location"))
                cur = urllib.parse.urljoin(cur, loc)
                continue
            if resp.status != 200:
                raise FetchError(T("cli.fetch.err.http", status=resp.status))
            cl = resp.getheader("Content-Length")
            if cl and cl.isdigit() and int(cl) > MAX_BYTES:
                raise FetchError(T("cli.fetch.err.too_big"))
            data = resp.read(MAX_BYTES + 1)
            if limit.over:
                raise TimeoutError("timeout")
            if len(data) > MAX_BYTES:
                raise FetchError(T("cli.fetch.err.too_big"))
            return data
        except (OSError, http.client.HTTPException) as e:
            raise FetchError(T("cli.fetch.err.interrupted", err=e))
        finally:
            conn.close()
    raise FetchError(T("cli.fetch.err.redirects", n=MAX_REDIRECTS))


def add_parser(sub):
    p = sub.add_parser("fetch", help=T("cli.fetch.help"))
    p.add_argument("url", help=T("cli.fetch.url"))
    p.add_argument("-o", "--out", required=True, metavar=T("cli.fetch.meta_out"), help=T("cli.fetch.out"))
    return p


def run(a):
    try:
        _check_out(a.out)
        check_url(a.url)
        data = download(a.url)
        path = save_image(data, a.out, a.url)
    except FetchError as e:
        print(T("cli.fetch.failed", err=e), file=sys.stderr)
        return 1
    print(T("cli.fetch.saved", path=path, n=len(data), url=a.url))
    return 0
