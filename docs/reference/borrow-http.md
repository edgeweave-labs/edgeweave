# Borrowing the Hub's network (BorrowLink HTTP profile)

A device that has no network of its own (a Wi-Fi network that is not there, no cellular link) can ask the Hub to make an HTTP request for it. The device sends
the request over a BorrowLink session with the **HTTP profile** ([BorrowLink PROTOCOL.md](../../deps/edgeweave-sdk/deps/borrowlink/docs/PROTOCOL.md) section 9) and the
Hub sends the answer back on the same session. For the app on the device nothing changes: it calls `net.http` and does not know which way the request went; the
order in which the device tries its ways out (Wi-Fi, then 4G, then a borrowed network) is the device's, in one place.

Implementation: `hub/borrowhttp.py`. Tests: `tests/test_borrow_http.py`; the Python device for tests is `tests/support_borrow.py`.

```
device ──BLE──▶ BLE bridge ──TCP (LAN listener)──▶ Hub: borrowhttp ──▶ the web
        (or Wi-Fi to the LAN listener)
```

The bridge only moves bytes ([BLE bridge](ble-bridge.md)); everything about HTTP is in the Hub.

## Where it listens

Only on the **LAN listener** (`weave hub --listen-lan`): it is the listener that proves who a device is. The listener of `127.0.0.1` (the local token) answers an HTTP-profile
HELLO with `RESET: UNSUPPORTED_PROFILE`, as it does for every profile but Message. A Hub that was started without the LAN listener has no executor.
In code, `Hub(..., lan_listen=(host, port), keys=...)` turns it on with the default fetch; `borrow_http=BorrowHttp(upstream=my_fetch)` replaces the fetch (tests) and
`borrow_http=False` turns it off.

## Who is asking

BorrowLink's HTTP profile carries no authentication, so EdgeWeave adds one, the same key as the device's other LAN authentication ([auth.md](auth.md)):
the standard 407 challenge with an HMAC over the whole request. The one definition (headers, nonces, the proof) is the SDK's
[borrow-http-auth.md](../../deps/edgeweave-sdk/docs/reference/borrow-http-auth.md); the Hub's part is:

| Step | What the Hub does |
|---|---|
| The first header line is not a `Proxy-Authorization: EdgeWeave ...` line | `407`, no nonce (nothing is carried out) |
| The line names a node that has no key, or whose `node_id` is not the one in HELLO | `RESET: SECURITY_ERROR` |
| A claim without a proof (the probe) | `407` with a new nonce for that node |
| A proof that does not match | `RESET: SECURITY_ERROR` |
| A good proof on a nonce that is spent, old or another node's | `407` with a new nonce; nothing is carried out (a replay does nothing) |
| A good proof on a fresh nonce | the permission checks, then the request |

Nonces: 16 random bytes, valid once and for 60 seconds, at most 8 outstanding per node and 512 in all (the oldest go first). They are kept in memory only.

## What is allowed

The permission is the node-level policy of the Hub for the category `network` (`Policy`) **and** the app's own answer: the proof carries the app's id and its `net` class as the device
reports it (the device only sends what its own gate allowed, so it is `auto`); anything else is refused. The per-app decision is one function (`hub/devbind.py`
`app_permission_error`), the same one that decides for the apps that bind through `hub.bind`.

The ceilings are the ones of the device's Wi-Fi route, so a request is allowed or refused the same way whichever way it travels:

| | Ceiling |
|---|---|
| URL | 512 bytes, `http` or `https` only |
| Method | GET, POST, PUT, PATCH, DELETE, HEAD (OPTIONS only as the probe, which never reaches a fetch) |
| Request headers (without the proof line) | 1024 bytes |
| Request body | 8192 bytes |
| Wait | the app's `timeout_s`, 1 to 30 seconds (everything counts: resolving, connecting, redirects, reading) |
| Answer body | the app's `max_bytes`, 1 to 32768 bytes |

**Targets.** The Hub never fetches for a device from itself: an address that is the Hub's own machine (loopback, `0.0.0.0`, `::`), a name that leads there, or a link-local address
(`169.254.0.0/16`, `fe80::/10`) is refused with `RESET: REJECTED`. The check is made where the name is resolved and the connection is made to the address that passed it, and again for
every redirect, so a name cannot be pointed at the Hub after the check. LAN addresses are allowed: the Wi-Fi route reaches them as well.

## The answer

The upstream status (4xx and 5xx are ordinary answers), the headers `Content-Type`, `Content-Length`, `ETag` and `Last-Modified` (at most 512 bytes together; the others are not passed on),
and the body up to `max_bytes`. A longer body is cut and the answer carries `EdgeWeave-Truncated: 1`. Every answer carries `Proxy-Authentication-Info: nextnonce="..."`: the device's next
request in the same window needs no probe. On the way out, request headers that are hop by hop (`Host`, `Connection`, `Content-Length`, `Transfer-Encoding`, `Proxy-*`...) are not passed on to the web; the Hub sets its own.
Redirects are followed up to four hops, like the Wi-Fi client; `https` uses the system's certificates.

## A refusal

| Why | BorrowLink RESET |
|---|---|
| The policy, the app's answer, a scheme, a method or a target that is not allowed | `REJECTED` |
| A ceiling | `LIMIT_EXCEEDED` |
| The Hub cannot resolve or reach anything | `NO_NETWORK` |
| No valid HTTP answer from the web | `UPSTREAM_FAILED` |
| No answer in time | `UPSTREAM_TIMEOUT` |
| A request that is not a valid HTTP-profile request | `PROTOCOL_ERROR` |
| An identity or proof that does not hold | `SECURITY_ERROR` |

The device maps them to its own error words; the core of BorrowLink never retries.

## The trace

`borrow_http` for a request that was carried out (the node, the app, the method, the **host** only, the status, the bytes of the answer, the milliseconds, `ok` or `truncated`),
`borrow_http_refused` for a refusal (the node and app when the proof got that far, and a short reason), `borrow_http_challenge` for a 407. Never the URL's path or query, the headers, the body, a key,
a nonce or a proof.

## Test client

`tests/support_borrow.py` `BorrowClient(host, port, name, key, app=...)` is a device in Python: `await client.request("GET", url, headers="Accept: */*")` does the probe, the proof and the retry
and returns a response (`status`, `body`, `header(name)`, `truncated`); a refusal raises `Refused(reason)` with the RESET reason. `exchange` sends one request message of your own (for tests that tamper with a request).
