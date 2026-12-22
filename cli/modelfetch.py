"""Fetching a model file (a board profile .toml) from a link, for `weave board import <url>` and the workbench's import-from-link.

Platform side: it uses cli/fetch.py's address checks (public addresses only), which the SDK's contract/boardlib.py must not know.
Refusals are `boardlib.LibraryError`s with a code (the platform catalog key board.err.<code>).
"""
import functools
import http.client
import urllib.parse

from cli import fetch
from contract.boardlib import LibraryError, MAX_BYTES

# One sentence for a port that is closed, one that is silent and one that speaks something else: which of them it was is not told to whoever typed the link.
NO_ANSWER = "no usable answer from the server"


def fetch_text(url, check=None, getter=None):
    """The text behind an http(s) link: public addresses only (cli/fetch.check_url, every redirect again), 30 s for all of it (cli/fetch.TOTAL), 256 KB.
    Nothing from the file is executed. `check` and `getter` are for tests."""
    with fetch.Limit() as limit:
        return _fetch_text(url, check or fetch.check_url, getter or functools.partial(fetch._get, limit=limit), limit)


def _fetch_text(url, check, getter, limit):
    cur = url
    for _ in range(fetch.MAX_REDIRECTS + 1):
        try:
            host, port, addrs = check(cur)
        except fetch.FetchError:
            raise LibraryError("url_refused") from None
        try:
            conn, resp = getter(cur, host, port, addrs[0])
        except (OSError, http.client.HTTPException, ValueError):
            raise LibraryError("url_failed", detail=NO_ANSWER) from None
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
            if limit.over:
                raise TimeoutError()
            if len(data) > MAX_BYTES:
                raise LibraryError("too_big", kb=MAX_BYTES // 1024)
            return data.decode("utf-8", "replace") if isinstance(data, bytes) else data
        except (OSError, http.client.HTTPException):
            raise LibraryError("url_failed", detail=NO_ANSWER) from None
        finally:
            conn.close()
    raise LibraryError("url_failed", detail="too many redirects")
