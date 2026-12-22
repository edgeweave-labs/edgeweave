# BorrowLink stream binding (TCP)

BorrowLink's native transport is BLE GATT. Devices on Wi-Fi, simulated devices and host services do not need BLE, so the platform
carries the same BorrowLink session and the same Message profile over a TCP byte stream. This page describes exactly what the platform
does on top of [BorrowLink's PROTOCOL.md](../../deps/edgeweave-sdk/deps/borrowlink/docs/PROTOCOL.md): the record format that wraps frames on a stream, the
session rules that differ from GATT, and the Hub's broker behavior where the protocol text is silent.

Everything not mentioned here (frame header, HELLO, ACCEPT, the five Message commands) follows PROTOCOL.md unchanged.

**Status.** This binding is the platform's implementation and a proposal for the upstream BorrowLink specification, which has a
draft that describes it from the protocol side ([draft-3-proposal.md](../../deps/edgeweave-sdk/deps/borrowlink/docs/draft-3-proposal.md)). The wording
"node" below follows the protocol: a node is any BorrowLink endpoint (a physical device, a simulated device, a host service or an app).

Implementation: `link/session.py` (records and session), `link/message.py` (commands), `link/wire.py` (frames), `hub/broker.py` and
`hub/hub.py` (broker). Tests: `tests/test_link_session.py`, `tests/test_link_wire.py`, `tests/test_broker.py`.

## 1. Record format

On the byte stream, every BorrowLink frame is preceded by 3 bytes:

| Offset | Field | Size | Meaning |
|---:|---|---:|---|
| 0 | channel | 1 | 0 Control, 1 Reliable, 2 Realtime |
| 1 | length | 2 | big-endian; length of the frame that follows, including its 3-byte frame header |
| 3 | frame | length | the BorrowLink frame as is (`seq` 2 bytes, `opcode` 1 byte, payload) |

The channel stands for the characteristic of the GATT transport, with the same rules as PROTOCOL.md section 7:

- **Control**: HELLO, ACCEPT, STATUS, RESET.
- **Reliable**: the DATA family (opcodes `0x00` to `0x03`).
- **Realtime**: the DATA family, only when the selected delivery is REALTIME.

The receiver checks the record header before it reads the body:

| Condition | Reaction |
|---|---|
| `length` larger than the receiver's own `max_rx_payload + 3` | `RESET: LIMIT_EXCEEDED` |
| channel greater than 2 | `RESET: PROTOCOL_ERROR` |
| frame shorter than its 3-byte header, or an unknown opcode | `RESET: PROTOCOL_ERROR` (`UNSUPPORTED_OPCODE` for an unknown opcode) |
| frame on the wrong channel for its opcode | `RESET: PROTOCOL_ERROR` |
| `seq` not the expected one | `RESET: PROTOCOL_ERROR` |
| DATA payload larger than `max_rx_payload` | `RESET: LIMIT_EXCEEDED` |

The length is checked before the channel, so both implementations answer the same bad data with the same reason. `length` has 16 bits,
so `max_rx_payload` can never be larger than 65532 on this transport.

## 2. Connection and session

- The initiator (a device) connects the TCP socket and immediately sends HELLO on the Control channel, with `seq` 0. The responder (the
  Hub) answers ACCEPT with `seq` 0. Each direction counts its own `seq`: HELLO and ACCEPT use 0, the first following frame uses 1. All
  frames (including STATUS and RESET) consume a `seq`.
- There is no ATT_MTU, so each side chooses its own `max_rx_payload` (the platform default is 2048) and uses the value announced by
  the peer when it sends. Choose at least 14: the initiator limits records to its own `max_rx_payload + 3` and an ACCEPT frame is 17 bytes.
- A logical message may span many DATA frames. The platform caps one logical message at 1 MiB (an implementation setting, not a protocol
  limit); a longer one is answered with `RESET: LIMIT_EXCEEDED`.
- Only RELIABLE delivery exists, because TCP is already reliable and ordered. If HELLO asks for REALTIME, the responder selects RELIABLE
  in ACCEPT, which PROTOCOL.md allows. A frame on the Realtime channel is a protocol error.
- The platform's responder accepts the **Message** profile on both listeners and the **HTTP** profile on the LAN listener only (a device borrowing the Hub's network, see
  [borrow-http.md](borrow-http.md): one request, one answer, no node joins the pool). Anything else, and HTTP on the token listener, gets `RESET: UNSUPPORTED_PROFILE`.
- A HELLO or ACCEPT that arrives in the middle of a session is a protocol error. The handshake has a 5 second time limit.
- **Closing.** `DATA_END_STREAM` ends only the direction of the side that sends it. When the peer ends its direction first, the Hub
  sends everything it still has queued, then its own `DATA_END_STREAM`, then closes the socket. A logical message cut off by
  `DATA_END_STREAM` (no `DATA_END_MESSAGE` before it) is a protocol error, not a clean close. A TCP connection that disappears without
  `DATA_END_STREAM` is treated as closed. `RESET` ends both directions at once.
- There is no bonding on TCP, so identity comes from the authentication of the next section.

## 3. Authentication

Two modes, by listener:

| Listener | Mode | How |
|---|---|---|
| `127.0.0.1` (always on) | token | The first Message after the session is established **must** be a PUBLISH to the manifest topic (`0x0001`), whose `auth` field carries the token that the Hub generated at start. Until the Hub has accepted that manifest, any other command gets `RESET: SECURITY_ERROR`. A wrong token is `SECURITY_ERROR`; a manifest that does not match the contract is `RESET: REJECTED`. |
| LAN address (off by default) | HMAC challenge-response | A mutual proof with a per-device key on the reserved topic `auth` (`0x0005`) comes before the manifest. See [auth.md](auth.md). |

The token mode is for processes on the same computer and sends the token in clear text, so it is not offered on the network.

In both modes the `node_id` in the manifest must equal the one in HELLO (else `SECURITY_ERROR`), and a name that already belongs to
another `node_id` is refused (`RESET: REJECTED`). A device that reconnects replaces its previous connection, which is closed with
`RESET: BUSY`. A node that announces nothing in time is closed (time limit: 5 seconds).

## 4. Reserved topics and the Hub's behavior

The topics the platform uses on top of the Message profile are defined in [`contract/capabilities.toml`](../../deps/edgeweave-sdk/contract/capabilities.toml):

| Topic | Name | Use |
|---:|---|---|
| `0x0001` | manifest | A node announces (and later re-announces) its capabilities. |
| `0x0002` | rpc_request | A call to a method of a capability. |
| `0x0003` | rpc_reply | The answer to a call. |
| `0x0004` | directory | Published by the Hub: the whole capability pool. |
| `0x0005` | auth | The LAN handshake; accepted only before the manifest. |
| `0x0100` and up | data points | Allocated by each node in its manifest. |

- A node PUBLISHes `0x0001`, `0x0002` and `0x0003` **to the Hub**; the Hub handles them itself and does not forward them to subscribers.
  Any other PUBLISH below `0x0100` is answered `REJECTED`. A PUBLISH on a data topic must be declared in the node's manifest and its
  payload must match the contract type, otherwise `REJECTED`.
- An `RpcRequest` may carry `app` (`AppIdentity`: `id`, `version`, `contract_version`): a device's system layer sends it for the calls of the app that runs on it (after `hub.bind`). The Hub then checks the
  permission for that app first ([apps that use the Hub](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-remote.md)) together with the mode of the permission class (one decision); a request without `app` is checked for the node itself. Requests without it (tools, Hub apps) are unchanged.
- To deliver an RPC request, the Hub sends a DELIVER to the target node with `source_node_id` set to the verified id of the caller; the
  reply goes back the same way. There is **no matching SUBSCRIBE**: the target could not have subscribed in advance because it does not
  know who will call. This is the one place where the platform steps outside the text of PROTOCOL.md.
- The directory (`0x0004`, source = the Hub) is published again on every change. Its queue policy is LATEST, so a new subscriber receives
  the full directory as soon as it subscribes.
- A node may subscribe to a data topic only if the source has announced it and the permission policy of the Hub allows it (for a device that has an app bound with `hub.bind`, that app's own permissions too)
  (`UNKNOWN_SOURCE`, `REJECTED` or `NOT_AUTHORIZED` otherwise). The only topic a node can subscribe to on the Hub itself is the directory.

## 5. Broker semantics that PROTOCOL.md leaves open

This is how `hub/broker.py` behaves. State is kept in memory only; a Hub restart forgets all of it.

**Identifiers.**

- An ACK for a PUBLISH or a DELIVER carries the `message_id` of the message it confirms in its `request_id` field. An ACK for SUBSCRIBE or
  UNSUBSCRIBE carries the `request_id` of the command.
- For every DELIVER the Hub numbers messages itself: one 16-bit counter per connected node, starting at 1. It does not reuse the
  publisher's `message_id`, so two publishers can never collide on the same subscriber.

**Subscriptions.**

- A subscription is exactly `(subscriber, source node_id, topic)`; there are no wildcards. Subscribing again replaces the old one.
- At most 256 subscriptions per subscriber; the 257th gets `NO_CAPACITY`.
- `lease_seconds` is 0: the subscription disappears when the connection ends. Non-zero: it lives at most that many seconds from the moment
  of subscribing (subscribing again restarts the time) and survives reconnects of the subscriber while the Hub keeps running. Once the node
  has re-announced after a reconnect, the Hub resends what is waiting in its mailboxes.

**Queue policies.**

| Policy | Offline subscriber | Notes |
|---|---|---|
| `ONLINE_ONLY` | message skipped | Nothing is kept. |
| `LATEST` | only the newest message is kept | A new LATEST subscription immediately receives the last message ever published on that (source, topic), even if the publisher is offline now. Sensor values and the directory rely on this. |
| `FIFO_BOUNDED` | up to 16 messages are kept | When full, the PUBLISH is answered `NO_CAPACITY`; neither an old nor a new message is dropped silently. |

A LATEST or FIFO message stays in the mailbox until the subscriber ACKs the DELIVER, so after a reconnect it is sent again: delivery is
**at least once**. A PUBLISH ACK of `ACCEPTED` only means the message was accepted or queued in this Hub, not that a subscriber received it.

**Backpressure.** The Hub queues at most 4096 outgoing messages per connection. A node that falls further behind is reset with
`RESET: LIMIT_EXCEEDED`; the Hub never drops a reliable message silently.

## 6. Open questions for the BorrowLink specification

Places where PROTOCOL.md does not say what the platform implements. The upstream draft collects the same list with the reference
implementation's behavior ([draft-3-proposal.md](../../deps/edgeweave-sdk/deps/borrowlink/docs/draft-3-proposal.md)).

1. **HELLO has no flags.** `KEEP_CONNECTED` exists only in the beacon, so a transport without beacons (the stream binding, sessions
   started by the host) cannot say whether the link should stay up after the session.
2. **No message that goes straight to one node.** Subscriptions name an exact `source_node_id` and topic, so a host cannot deliver "someone
   calls you" to a node that has not subscribed. The platform uses a direct DELIVER on reserved topics (section 4). A reserved topic range
   meaning "point to point, no subscription" would make that part of the protocol.
3. **Which id an ACK carries.** ACK has only `request_id`, PUBLISH and DELIVER only `message_id`. The platform puts the `message_id` into
   the ACK's `request_id`.
4. **Whose `message_id` a DELIVER carries.** The platform numbers DELIVERs per subscriber (section 5). The text only says that the publisher
   increments per topic.
5. **Which RESET reason for a gap in `seq`.** The platform answers `PROTOCOL_ERROR`.
6. **Subscriptions and leases across sessions.** It is not stated whether a non-zero lease keeps the subscription when the same node opens a
   new session, or when the host restarts. The platform keeps subscriptions and mailboxes across reconnects of a running Hub and nothing
   across a Hub restart, which leaves the lease as the retention time of a mailbox.
7. **Authentication of a stream transport.** GATT has bonding, TCP has nothing. See the proposal at the end of [auth.md](auth.md): an
   optional session pre-handshake, and per-message protection (TLS or a frame MAC) as a separate optional layer.
