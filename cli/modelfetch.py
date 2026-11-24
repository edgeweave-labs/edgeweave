"""Fetching a model file (a board profile .toml) from a link, for `weave board import <url>` and the workbench's import-from-link.

Platform side: it uses cli/fetch.py's address checks (public addresses only), which the SDK's contract/boardlib.py must not know.
Refusals are `boardlib.LibraryError`s with a code (the platform catalog key board.err.<code>).
"""
import http.client
import urllib.parse

from cli import fetch
from contract.boardlib import LibraryError, MAX_BYTES


def fetch_text(url, check=None, getter=None):
    """The text behind an http(s) link: public addresses only (cli/fetch.check_url, every redirect again), 15 s, 256 KB.
    Nothing from the file is executed. `check` and `getter` are for tests."""
    check = check or fetch.check_url
    cur = url
    for _ in range(fetch.MAX_REDIRECTS + 1):
        try:
            host, port, addrs = check(cur)
        except fetch.FetchError:
            raise LibraryError("url_refused") from None
        try:
            conn, resp = (getter or fetch._get)(cur, host, port, addrs[0])
        except (OSError, http.client.HTTPException) as e:
            raise LibraryError("url_failed", detail=str(e)) from None
        try:
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc:
                    raise LibraryError("url_failed", detail="redirect without Location")
                cur = urllib.parse.urljoin(cur, loc)
                continue
            if resp.status != 200:
                raise LibraryError("url_failed", detail="HTTP %d" % resp.status)
            cl = resp.getheader("Content-Length")
            if cl and cl.isdigit() and int(cl) > MAX_BYTES:
                raise LibraryError("too_big", kb=MAX_BYTES // 1024)
            data = resp.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise LibraryError("too_big", kb=MAX_BYTES // 1024)
            return data.decode("utf-8", "replace") if isinstance(data, bytes) else data
        except (OSError, http.client.HTTPException) as e:
            raise LibraryError("url_failed", detail=str(e)) from None
        finally:
            conn.close()
    raise LibraryError("url_failed", detail="too many redirects")
