# Apps on a device that use the Hub's capabilities

This page is the design of APP-REMOTE: how an app that runs on a device (the Metalio PDA) uses capabilities that are not the device's own: another node's temperature, the Hub's
`hub.apps` (the store app installs apps through it). The decisions are in [SPEC-METALIO.md](../../SPEC-METALIO.md) §4.1 (2, 3). The API an app sees is in
[../reference/app-api.md](../reference/app-api.md); how apps get onto the device is in [metalio-apps.md](metalio-apps.md).

## Who owns what

| Thing | Owner | Where |
|---|---|---|
| The rule of binding: which capability a need is bound to, and that an app prefers the providers of the node it runs on | The Hub, once | `hub/binding.py`; the apps that run on the Hub use the same two functions |
| Who an app is on a device (id, version, contract version) and the per-app permission check | The Hub | `hub/devbind.py` (`hub.bind`, `DeviceBinder.check`) |
| What the owner answered for an app (`自動`, `先問我`, `不允許`) and the question page | The device | `firmware/ew_system/perm.c` (unchanged): the Hub only records what the device reports |
| The wire: `RpcRequest` (with the app), `SUBSCRIBE`, `DELIVER`, the session | BorrowLink and `contract/capabilities.toml`; this repository defines no second format | `firmware/node_core` encodes, `hub/hub.py` routes |
| Handing the app's calls to the connection, the answers back, offline | The device's system layer | `firmware/ew_system/remote.c` |

There is no second binder on the device: when the Hub cannot be asked, the device does not run a copy of the Hub's rule (see [Offline](#offline-and-coming-back)).

## Binding

When an app starts, the system layer decides whether the Hub has anything to say: a need that has no provider on the device, or a need that asks for `all` of a kind (other nodes may have more),
goes to the Hub; an app whose needs are all `one` and all provided by the device itself is bound without a round trip, which is what the Hub would answer (the node's own providers come first).
Otherwise the system layer calls `hub.bind.bind` and waits for the answer (at most `EW_BIND_WAIT_MS`, on the ui task; it is the only wait the ui task does for the Hub).

The request carries:

- the identity of the app: `id`, `version` (from `app.toml`) and `contract_version` (today the contract version of the firmware: the app manifest has no field for it yet);
- `perms`: the answers of the owner for this app, `net`, `notify`, `control`, each `auto`, `ask` or `deny` (from the device's store; a built-in system app is always `auto`);
- `needs`: the needs of `app.toml` as they are (name, kind, count, optional, `where`);
- `own`: the capabilities the device's system layer provides itself (id and kind), because the Hub knows only what the device declared in its manifest.

The Hub binds with `hub/binding.py` and answers, for each need, the capabilities: for a device's own provider `own = true` (the device uses its local table, nothing on the wire), for the rest the
node, the node id, the capability id, its spec and the topic of every data point. The Hub also lends its own capabilities to apps (`hub.apps`: `bindable` extensions of the Hub control).
A required need that nothing provides makes the answer `ok = false` with the reasons: the app does not start and the home screen says why, as for a local need that is missing.

The Hub records the bound app of the node (a device has one foreground app) and the permissions it reported. A new bind, `release` (the app stopped) or the end of the node's session replaces or drops it.
The Hub keeps nothing on disk for this: the device binds again when it is connected, and that is the only moment it needs to be known.

## Calls and subscriptions

After the binding the app uses the capability exactly as a local one. A call becomes a `RpcRequest` to the node that provides the capability (`to` is the node id, the Hub itself for `hub.apps`), with
the app's identity in `app`. The Hub checks the permission twice: per app first (`DeviceBinder.check`), then for the node as before. `app` goes no further than the Hub: the request it forwards to the node is built again without it ([RpcRequest](../reference/rpc-request.md)).

| Category of the capability | Class of the app | Hub's answer when the class is `auto`, `deny`, `ask` |
|---|---|---|
| `control` | `control` (`控制其他裝置`) | passes, `denied: ...`, `ask: ...` |
| `network` | `net` | passes, `denied: ...`, `ask: ...` |
| `read` | none | passes (the node-level policy still applies) |

`ask` is the question to the owner, and the owner is on the device: the system layer opens its question page (the same page as for the device's own classes), the answer is stored on the device and the
app is started again; it binds again, and the Hub now sees the answer. A request that names an app other than the one the node has bound is `not_bound`.

A call does not wait on the ui task. It is queued, `node_core` takes it in its loop and sends it, the answer comes back through the hook and is delivered as an event; the app (a coroutine) is
suspended in the meantime, as for `net.http`. This matters for `hub.apps.install` on the device itself: the Hub pushes the app to this device, and the swap is done by the ui task.
The answer has the same shape as a local one: a result table with `ok`; every refusal is `ok = false` and an `error` with a code (`offline`, `denied`, `ask`, `not_bound`, `timeout`, `too_large`, `busy`).

A subscription is a BorrowLink `SUBSCRIBE` for the source node and the topic of the data point (`LATEST` except for `input.*`, whose events are not replayed). It ends with the session; the system layer
subscribes again after a rebind and unsubscribes when the app stops. Data points arrive as `DELIVER` and go to the app as events.

## Offline and coming back

The system layer knows whether the Hub is usable from `node_platform.hub_link`: the session is open, authenticated and the manifest accepted, not just a TCP connection.

- **The Hub is not reachable when the app starts.** The needs the device can provide itself are bound to the device (these are the own part of every binding, because the Hub's rule puts the node's own
  providers first; so nothing is lost by not asking). Every other need gets an offline capability: the app holds it, its calls answer `offline`, and the app decides what to show. A need that only the device's
  system layer could provide (a motor the board does not have) is not offline, it is missing: the app does not start.
- **The Hub goes away while the app runs.** The borrowed capabilities become offline (`lost`; `cap.online = false`), calls in flight and queued answer `offline`, the app keeps running.
- **The Hub comes back.** The system layer binds the foreground app again, the same handles come back with the possibly new provider (`found` carries node, id and spec) and `cap:on_link(fn)` handlers are
  called with `true`; subscriptions are made again. The Hub had forgotten the app when the session ended, so this is also what registers it again with the owner's current answers.

## What the device spends

Everything of the system layer lives in its own block, which is in PSRAM on the board. It grows by about 11 KB: 6 calls in flight (296 bytes each), one record per borrowed capability
(320 bytes, at most 28 handles), 24 queued subscription operations (16 bytes) and 4 queued data points. `node_core` adds a table of 8 calls waiting for an answer
(`NODE_REMOTE_PENDING`, 24 bytes each, in the node block, also PSRAM) and keeps no buffer for it: requests are encoded into the existing 4 KiB output buffer, so
the arguments of one call are at most 3600 bytes; an answer can be as large as the receive buffer (128 KiB on the Metalio, `NODE_RPC_MAX`) and is copied once into PSRAM until the ui task has delivered it.
Internal RAM does not grow (no new static buffer, a few hundred bytes of stack on the net task and the ui task); the image grows by about 10 KB of flash (2,300,992 to 2,311,072 bytes of the app).

## What this does not do

- An app on the device cannot yet ask for a `count = "all"` need to grow after it started: the handles are fixed when it starts, as for an app on the Hub; a node that appears later is used after the next start.
- The catalogue of the store can be larger than the receive buffer for a very long list; paging belongs to the store app (`hub.apps.catalog` has no paging yet).
- `contract_version` is the firmware's until `app.toml` can declare its own (backlog SYS-2).
