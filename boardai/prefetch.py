"""Documents the program downloads for the agent before it starts.

The agent has no shell and its WebFetch cannot read a PDF as text, but the schematic and the datasheet are usually PDFs, and they are the
documents that decide a pin. So the program fetches them (cli/fetch.py `download`: public addresses only, a limit for the size and for the time; nothing is
executed) and puts them in the agent's `uploads/` folder, where the agent's Read tool opens PDFs page by page.

What is fetched: each start link that is itself a PDF, and the PDFs that a start page links to on the same site (the same registrable
domain, so a schematic on `files.example.com` is found from `wiki.example.com`, and an advertisement is not). At most `max_files`.
A fetch that fails is skipped: the agent can still try WebFetch on the page.
"""
import html
import re
import time
import urllib.parse

from cli import fetch

PAGE_LIMIT = 2 * 1024 * 1024
DOCUMENT = 120                   # seconds for one document: it can have 10 MB, a page has the time of every other download (fetch.TOTAL)
ALL = 180                        # seconds for all of them together: the job waits for the documents, and there can be a dozen links
HREF_RE = re.compile(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)         # quoted or not: minified pages drop the quotes
PDF_PATH = re.compile(r"\.pdf$", re.I)


def site_of(host):
    parts = (host or "").lower().rstrip(".").split(".")
    return ".".join(parts[-2:])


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


def prefetch(urls, max_files=4, max_bytes=10 * 1024 * 1024):
    """[(file name, source url, bytes)] of the PDFs found for these start links (see the module text)."""
    found, seen, taken = [], set(), set()
    end = time.monotonic() + ALL

    def get(u, size, seconds):
        """The file, or None: not every link works, and the agent can try the page itself."""
        left = end - time.monotonic()
        try:
            return fetch.download(u, max_bytes=size, seconds=min(seconds, left), accept="application/pdf,text/html;q=0.8,*/*;q=0.5") if left > 0 else None
        except fetch.FetchError:
            return None

    def add(u, data):
        if len(found) < max_files and u not in seen:
            seen.add(u)
            found.append((_name(u, taken), u, data))
    for start in urls:
        if len(found) >= max_files:
            break
        got = get(start, max_bytes, DOCUMENT) if start.lower().split("?")[0].endswith(".pdf") else get(start, PAGE_LIMIT, fetch.TOTAL)
        if got is None:
            continue
        if _is_pdf(got.data, got.type):
            add(start, got.data)
            continue
        site = site_of(urllib.parse.urlsplit(start).hostname)
        for link in pdf_links(got.data.decode("utf-8", "replace"), start):
            if len(found) >= max_files:
                break
            if site_of(urllib.parse.urlsplit(link).hostname) != site or link in seen:
                continue
            doc = get(link, max_bytes, DOCUMENT)
            if doc is not None and _is_pdf(doc.data, doc.type):
                add(link, doc.data)
    return found
