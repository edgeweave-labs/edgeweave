"""Documents the program downloads for the agent before it starts.

The agent has no shell and its WebFetch cannot read a PDF as text, but the schematic and the datasheet are usually PDFs, and they are the
documents that decide a pin. So the program fetches them (public addresses only, size limits, redirects checked again each time, nothing
executed) and puts them in the agent's `uploads/` folder, where the agent's Read tool opens PDFs page by page.

What is fetched: each start link that is itself a PDF, and the PDFs that a start page links to on the same site (the same registrable
domain, so a schematic on `files.example.com` is found from `wiki.example.com`, and an advertisement is not). At most `max_files`.
A fetch that fails is skipped: the agent can still try WebFetch on the page.
"""
import html
import http.client
import re
import urllib.parse

from cli import fetch

PAGE_LIMIT = 2 * 1024 * 1024
HREF_RE = re.compile(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)         # quoted or not: minified pages drop the quotes
PDF_PATH = re.compile(r"\.pdf$", re.I)


def site_of(host):
    parts = (host or "").lower().rstrip(".").split(".")
    return ".".join(parts[-2:])


def fetch_bytes(url, limit, check=None, getter=None):
    """(bytes, content type) of a public http(s) address; None when it cannot be fetched (refused address, error, too big)."""
    check = check or fetch.check_url
    cur = url
    for _ in range(fetch.MAX_REDIRECTS + 1):
        try:
            host, port, addrs = check(cur)
            conn, resp = (getter or _get)(cur, host, port, addrs[0])
        except (fetch.FetchError, OSError, http.client.HTTPException):
            return None
        try:
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc:
                    return None
                cur = urllib.parse.urljoin(cur, loc)
                continue
            if resp.status != 200:
                return None
            cl = resp.getheader("Content-Length")
            if cl and cl.isdigit() and int(cl) > limit:
                return None
            data = resp.read(limit + 1)
            if len(data) > limit:
                return None
            return data, (resp.getheader("Content-Type") or "").lower()
        except (OSError, http.client.HTTPException):
            return None
        finally:
            conn.close()
    return None


def _get(url, host, port, ip):
    u = urllib.parse.urlsplit(url)
    cls = fetch._PinnedHTTPS if u.scheme == "https" else fetch._PinnedHTTP
    conn = cls(host, port, ip, timeout=fetch.TIMEOUT)
    conn.request("GET", (u.path or "/") + ("?" + u.query if u.query else ""),
                 headers={"User-Agent": fetch.USER_AGENT, "Accept": "application/pdf,text/html;q=0.8,*/*;q=0.5", "Connection": "close"})
    return conn, conn.getresponse()


def _is_pdf(data, ctype):
    return data[:5] == b"%PDF-" or "application/pdf" in ctype


def _name(url, taken):
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])).strip("._") or "document.pdf"
    if not base.lower().endswith(".pdf"):
        base += ".pdf"
    base = base[-80:]
    while base in taken:
        base = "_" + base
    taken.add(base)
    return base


def pdf_links(page, base_url):
    """Absolute addresses of the PDFs a page links to, without repeats: schematics first, then the others in page order."""
    out = []
    for m in HREF_RE.finditer(page):
        raw = html.unescape(m.group(1) or m.group(2) or m.group(3) or "").split("#")[0]
        u = urllib.parse.urljoin(base_url, raw)
        sp = urllib.parse.urlsplit(u)
        if PDF_PATH.search(sp.path) and sp.scheme in ("http", "https") and u not in out:
            out.append(u)
    return sorted(out, key=lambda u: 0 if re.search(r"sch", urllib.parse.urlsplit(u).path.rsplit("/", 1)[-1], re.I) else 1)


def prefetch(urls, max_files=4, max_bytes=10 * 1024 * 1024, check=None, getter=None):
    """[(file name, source url, bytes)] of the PDFs found for these start links (see the module text)."""
    found, seen, taken = [], set(), set()

    def add(u, data):
        if len(found) < max_files and u not in seen:
            seen.add(u)
            found.append((_name(u, taken), u, data))
    for start in urls:
        if len(found) >= max_files:
            break
        is_pdf_link = start.lower().split("?")[0].endswith(".pdf")
        got = fetch_bytes(start, max_bytes if is_pdf_link else PAGE_LIMIT, check, getter)
        if got is None:
            continue
        data, ctype = got
        if _is_pdf(data, ctype):
            add(start, data)
            continue
        site = site_of(urllib.parse.urlsplit(start).hostname)
        for link in pdf_links(data.decode("utf-8", "replace"), start):
            if len(found) >= max_files:
                break
            if site_of(urllib.parse.urlsplit(link).hostname) != site or link in seen:
                continue
            doc = fetch_bytes(link, max_bytes, check, getter)
            if doc is not None and _is_pdf(*doc):
                add(link, doc[0])
    return found
