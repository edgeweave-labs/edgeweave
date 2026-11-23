"""weave fetch：把網路上的圖片素材抓進 <app>/assets/。

防線：只准 http/https、不連內網（含解析結果與每次轉址）、只存內容真的是 svg/png/jpg/webp、單檔 2MB、只寫 <app>/assets/。
check_url 是內網位址清單的唯一主人（vibe guard 之後直接呼叫它）。
"""
import http.client
import ipaddress
import os
import socket
import ssl
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from cli.lang import T

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = 15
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


def check_url(url, resolve=None):
    """通過回傳 (host, port, [ip…])；否則 raise FetchError。"""
    try:
        u = urllib.parse.urlsplit(url or "")
        host, port = u.hostname, u.port
    except ValueError:
        raise FetchError("網址格式不對")
    if u.scheme not in ("http", "https"):
        raise FetchError("只准 http/https 網址")
    if not host:
        raise FetchError("網址沒有主機名")
    h = host.lower().rstrip(".")
    if h == "localhost" or h.endswith(".localhost"):
        raise FetchError("不連內網位址：%s" % host)
    try:
        addrs = [str(ipaddress.ip_address(h.split("%")[0]))]
    except ValueError:
        try:
            addrs = list((resolve or _default_resolve)(host))
        except Exception as e:  # noqa: BLE001
            raise FetchError("解析不到主機 %s：%s" % (host, e))
    if not addrs:
        raise FetchError("解析不到主機 %s" % host)
    for a in addrs:
        try:
            ip = ipaddress.ip_address(str(a).split("%")[0])
        except ValueError:
            raise FetchError("主機 %s 解析結果不正常：%s" % (host, a))
        if _internal(ip):
            raise FetchError("不連內網位址：%s（%s）" % (host, a))
    return host, port or (443 if u.scheme == "https" else 80), addrs


def _check_out(out):
    p = Path(os.path.realpath(os.path.abspath(os.path.expanduser(str(out)))))
    if p.parent.name != "assets" or not (p.parent.parent / "app.toml").is_file():
        raise FetchError("只能存進 <app>/assets/（app 資料夾裡要有 app.toml）：%s" % out)
    if not p.name or p.name.startswith(".") or p.name == "SOURCES.md":
        raise FetchError("檔名不可用：%s" % p.name)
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
            raise FetchError("SVG 含 DTD／實體宣告，不收")
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            return None
        if root.tag.rpartition("}")[2].lower() != "svg":
            return None
        for el in root.iter():
            if el.tag.rpartition("}")[2].lower() in ("script", "foreignobject"):
                raise FetchError("SVG 含 script／foreignObject，不收")
            for k in el.attrib:
                if k.rpartition("}")[2].lower().startswith("on"):
                    raise FetchError("SVG 含事件屬性（%s），不收" % k)
        return "svg"
    return None


def save_image(data, out, source):
    """驗證內容與路徑後原子寫入，並在 SOURCES.md 記一行。回傳實際路徑。"""
    path = _check_out(out)
    if len(data) > MAX_BYTES:
        raise FetchError("檔案超過 2MB 上限")
    kind = _sniff(data)
    if kind is None:
        raise FetchError("內容不是 svg/png/jpg/webp 圖片")
    ext = path.suffix.lower().lstrip(".")
    ext = {"jpeg": "jpg"}.get(ext, ext)
    if ext != kind:
        raise FetchError("副檔名（.%s）和內容（%s）不符" % (ext or "無", kind))
    if not path.parent.is_dir():
        raise FetchError("資料夾不存在：%s" % path.parent)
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


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, port, ip, **kw):
        super().__init__(host, port, **kw)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, **kw):
        super().__init__(host, port, context=ssl.create_default_context(), **kw)
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _get(url, host, port, ip):
    u = urllib.parse.urlsplit(url)
    cls = _PinnedHTTPS if u.scheme == "https" else _PinnedHTTP
    conn = cls(host, port, ip, timeout=TIMEOUT)
    target = (u.path or "/") + ("?" + u.query if u.query else "")
    conn.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": "image/*", "Connection": "close"})
    return conn, conn.getresponse()


def download(url, resolve=None):
    """下載圖片位元組；自己處理轉址（每跳重驗、最多 3 跳），超過 MAX_BYTES 立刻停。"""
    cur = url
    for _ in range(MAX_REDIRECTS + 1):
        host, port, addrs = check_url(cur, resolve)
        try:
            conn, resp = _get(cur, host, port, addrs[0])
        except (OSError, http.client.HTTPException) as e:
            raise FetchError("連線失敗：%s" % e)
        try:
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc:
                    raise FetchError("轉址沒有 Location")
                cur = urllib.parse.urljoin(cur, loc)
                continue
            if resp.status != 200:
                raise FetchError("對方回應 HTTP %d" % resp.status)
            cl = resp.getheader("Content-Length")
            if cl and cl.isdigit() and int(cl) > MAX_BYTES:
                raise FetchError("檔案超過 2MB 上限")
            data = resp.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise FetchError("檔案超過 2MB 上限")
            return data
        except (OSError, http.client.HTTPException) as e:
            raise FetchError("下載中斷：%s" % e)
        finally:
            conn.close()
    raise FetchError("轉址超過 %d 次" % MAX_REDIRECTS)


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
