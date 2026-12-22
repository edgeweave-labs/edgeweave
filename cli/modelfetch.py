"""Fetching a model file (a board profile .toml) from a link, for `weave board import <url>` and the workbench's import-from-link.

cli/fetch.py `download` does it; this file says how big a model file may be and turns a refusal into the one of the library: a `boardlib.LibraryError` with a code (the platform catalog key
board.err.<code>) and, in `detail`, the reason in words that are still in no language (i18n.Tr). The SDK's contract/boardlib.py must not know about the network.
"""
from cli import fetch
from contract.boardlib import LibraryError, MAX_BYTES


def fetch_text(url):
    """The text behind an http(s) link. Nothing from the file is executed."""
    try:
        return fetch.download(url, max_bytes=MAX_BYTES, accept="text/plain, */*;q=0.5").data.decode("utf-8", "replace")
    except fetch.TooBig:
        raise LibraryError("too_big", kb=MAX_BYTES // 1024) from None
    except fetch.FetchError as e:
        raise LibraryError("url_refused" if isinstance(e, fetch.Refused) else "url_failed", detail=e.why) from None
