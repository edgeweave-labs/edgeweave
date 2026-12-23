# LAN authentication (HMAC challenge-response)

Devices that connect to the Hub over the local network prove who they are with a per-device secret key, and the Hub proves to the
device that it knows the same key. This page describes the handshake, where the keys live, how to turn the LAN listener on, and what
the scheme does and does not protect against.

Implementation: `hub/auth.py` (Hub side and the Python client), `firmware/node_core/node_core.c` (`do_auth`, device side),
tests in `tests/test_auth.py`. The handshake rides on the [stream binding](stream-binding.md) of BorrowLink; it is also offered to
the BorrowLink specification as a proposal (last section).

## Why not the token

The Hub always listens on `127.0.0.1` with a random token that is generated at start and handed to local tools and apps through the
Hub connection file. That is fine for processes on the same computer. It is not fine on a network: the token would travel in clear
text and every device would share one secret. So the LAN listener is a separate port that accepts only devices that complete an
HMAC challenge-response with **their own key**:

- one pre-shared key per device (32 random bytes, for example `openssl rand -hex 32`);
- both sides authenticate (HMAC-SHA256), so a fake Hub cannot fool a device either;
- the Hub processes **no message** from a connection until the handshake has passed.

## Turning on the LAN listener

The LAN listener is off by default.

```
bin/weave hub --listen-lan 192.0.2.20:7788
bin/weave hub --production --listen-lan 192.0.2.20:7788     # the live Hub, same option
```

| Rule | Why |
|---|---|
| The address must be one concrete address of this computer. `0.0.0.0`, `::`, `*` and the empty string are refused. | The Hub must not listen on every interface by accident. |
| At least one key must be known, otherwise the listener is not opened. | The LAN port must never fall back to the plaintext token. |
| Port `0` lets the system pick one. The Hub prints the address it listens on. | |
| The listener on `127.0.0.1` keeps working unchanged for local tools and apps. | The LAN port is a second, separate port. |

`--secrets FILE` chooses the file with the device keys (default: see [Where the keys live](#where-the-keys-live)). The address and port
of the LAN listener are written to the Hub connection file as `lan_host` and `lan_port`; [`weave ble-bridge`](ble-bridge.md) reads them.

In code: `Hub(token, keys={device_name: key_bytes}, lan_listen=(address, port))`.

## The handshake

It runs right after the BorrowLink session is established (HELLO / ACCEPT) and before the device announces its capabilities. Messages
use the reserved topic `auth` (`0x0005`) of the Message profile; the payload types `AuthHello`, `AuthChallenge` and `AuthResponse` are
defined in [`contract/capabilities.toml`](../../deps/edgeweave-sdk/contract/capabilities.toml).

`Nn` and `Nh` are 16 random bytes made fresh by the device and by the Hub for every session. `K` is the key of this device.
`id_n` and `id_h` are the `node_id` values of the device and of the Hub from HELLO / ACCEPT (8 bytes, big-endian).

```
device -> Hub    PUBLISH auth   AuthHello      { nonce: Nn }
Hub    -> device ACK
Hub    -> device DELIVER auth   AuthChallenge  { nonce: Nh, proof: P_hub }
device -> Hub    ACK            (of that DELIVER)
                 the device checks P_hub; if wrong it sends RESET: SECURITY_ERROR and never sends its own proof
device -> Hub    PUBLISH auth   AuthResponse   { proof: P_node }
Hub    -> device ACK            (the Hub checked P_node; if wrong it sends RESET: SECURITY_ERROR instead)
device -> Hub    PUBLISH manifest ...           (from here on identical to the token mode; the `auth` field of the manifest is empty)
```

```
P_hub  = HMAC-SHA256(K, "edgeweave-auth-v1:hub"  || id_n || id_h || Nn || Nh)
P_node = HMAC-SHA256(K, "edgeweave-auth-v1:node" || id_n || id_h || Nn || Nh)
```

What each part is for:

| Element | Effect |
|---|---|
| Different label per direction | A proof made by one side cannot be reflected back as the proof of the other side. |
| `node_id` of both sides inside the MAC | A key belongs to exactly one device. The Hub finds the key from the `node_id` in HELLO, and the name in the manifest must be the owner of that key. |
| Fresh nonce from each side every session | Replaying a recorded response is useless: the Hub sends a new `Nh`, so the old `P_node` does not match. No clock or counter is needed (sleeping devices have no reliable clock). |
| Constant-time comparison | `hmac.compare_digest` on the Hub, `node_ct_equal` on the device. |
| Device checks the Hub first | A device never reveals a proof to a party that has not proved the key. |

Failure behavior of the Hub:

- The first message must be `AuthHello` on the `auth` topic. Anything else (a manifest, a subscription, an RPC) before authentication
  gets `RESET: SECURITY_ERROR`; nothing is processed and nothing reaches the manifest, subscribe or RPC trace.
- An unknown device (no key for that `node_id`), a wrong-size nonce, a malformed message or a wrong proof also get
  `RESET: SECURITY_ERROR`.
- Each step has a time limit of `first_message_timeout` (5 seconds). If the peer sends nothing, resets, or closes during the handshake,
  the Hub closes the connection and writes the real reason to its trace (`link_rejected`), not a generic "timeout".
- A successful handshake is traced as `auth_ok`. After it, the `auth` topic is reserved: a later PUBLISH to it is rejected.
- After the handshake the manifest is checked as usual, plus: its `name` must be the name that owns the key, and its `node_id` must equal
  the one in HELLO (both mismatches give `RESET: SECURITY_ERROR`).

## Where the keys live

**The secrets file.** A plain `KEY=VALUE` file (never executed, no variable expansion, `#` starts a comment). The default location is
`secrets.env` in the secrets folder, which is `~/.config/edgeweave` unless the `secrets_dir` setting of `edgeweave.toml` says
otherwise; the `secrets` setting or `--secrets` points at another file. The permissions must be `0600`; a file readable by others is
refused. A commented template is [`config/edgeweave.env.example`](../../config/edgeweave.env.example). The file has to exist when the LAN
listener is turned on, but it may hold no device key if all keys come from pairing (below).

| Field | Meaning |
|---|---|
| `EDGEWEAVE_NODE_NAME` and `EDGEWEAVE_NODE_KEY` | One device: its unique name (the `node_id` is computed from it) and its key (hex, at least 16 bytes, 32 recommended). |
| `EDGEWEAVE_NODE_KEYS` | More devices for the Hub: `name:key,name:key,...`. |
| `EDGEWEAVE_WIFI_SSID`, `EDGEWEAVE_WIFI_PASSWORD`, `EDGEWEAVE_HUB_HOST`, `EDGEWEAVE_HUB_PORT` | Read by `weave device build` only; the Hub address is the LAN listener above. |

**Building firmware.** `weave device build <model>` reads the Wi-Fi settings, the Hub address and the device's name and key from a secrets
file (one per model by default; `--env FILE` chooses another) and compiles them into the firmware image. It refuses a key that is still
the all-zero placeholder of the template. `--test-values` builds with fake values for a test image that cannot be flashed.

**Pairing from the workbench or the CLI.** `weave device add --model <id> --pair` (or the **Add** button of the workbench; see
[Add a device](../guides/add-a-device.md)) asks the live Hub to make a key for a device id (`hub.devices.pair`). The key is shown **once**,
is kept in `pairing.json` inside the Hub's state folder (mode `0600`), and the running Hub accepts it immediately and after a restart.
A device id is 1 to 32 letters, digits, dot, dash or underscore, starting with a letter or digit. `hub.devices.unpair` withdraws a key
only while the device has never connected. Only the owner's own tools can make or withdraw a key, or remove and restore a device; no device
and no app can. The live Hub merges the pairing keys with the keys from the secrets file when it starts with
`--listen-lan`; a Hub without `--production` (`weave hub`) reads the secrets file only.

**The `node_id`.** A device has no provisioning step: `node_id` is the first 8 bytes of `SHA-256("edgeweave:node:" + name)` read as a
big-endian integer (never 0). Two names that map to the same `node_id` are refused.

Handling rules:

- Keys, Wi-Fi names and passwords never go into the repository, into logs or into commits. Traces and logs contain no keys (tested).
- A key is inside the firmware image, in clear text. Treat firmware images (`<board pack>/build/fw/idf-*/`) and flash backups as secrets.
- The platform's firmware does not enable flash encryption or secure boot, so anyone who holds the device can read its key out of the flash.
- There is no key-rotation command. Replacing a key means building the device firmware again with the new key and changing the Hub's
  copy (for a key in the secrets file: edit the file and restart the Hub).

## What this protects against, and what it does not

It stops:

- **Strangers on the network.** Without the key nobody can announce a device, subscribe or call an RPC.
- **A fake Hub.** A device verifies the Hub's proof before it sends anything of its own.
- **Replay of a recorded handshake.** Every session uses new nonces on both sides.
- **A stolen key spreading.** Every device has its own key, so a leaked key affects one device only.

It does **not** stop:

- **Eavesdropping on the LAN.** After the handshake everything (scenes, sensor values, RPC) is plain text. There is no TLS.
- **Insertion or modification inside an established connection.** The handshake proves identities once, at the start. There is no
  per-message MAC, so someone who can inject packets into that TCP connection (a man in the middle on the same network) can insert or change
  messages.
- **Someone holding the device or a flash backup.** The key can be read from the flash (see above).
- **Denial of service.** Anyone on the LAN can keep connecting and failing. The Hub bounds each handshake in time but does not rate-limit.

Closing the first two needs TLS or a per-message MAC; that belongs to the transport layer of the stream binding, not to this handshake.
Use the LAN listener on a network you trust.

## Proposal for BorrowLink: authentication of the stream binding

(Relates to the stream binding described in [stream-binding.md](stream-binding.md). This is what EdgeWeave does today, offered to
BorrowLink to decide whether to adopt it in the protocol.)

1. **The stream binding needs an authentication layer of its own.** GATT has bonding; TCP has nothing. An optional session pre-handshake
   defined once by the protocol is better than every application inventing its own.
2. **Suggested shape.** After HELLO / ACCEPT and before any Message-profile command, both sides exchange a nonce and prove possession of a
   pre-shared key (HMAC-SHA256, a different label per direction, both `node_id` values and both nonces bound in). Until it has passed, the
   receiver answers every other frame with `RESET: SECURITY_ERROR`.
3. **What BorrowLink would have to define.** How the handshake messages are carried (EdgeWeave uses a reserved topic of the Message
   profile, `0x0005`; at the protocol level it could be two new opcodes after HELLO), the nonce and proof sizes (16 and 32 bytes here), and
   the RESET reason on failure (`SECURITY_ERROR`, already defined).
4. **Replay protection comes from the fresh nonces** of both sides; no clock or counter is required.
5. **Per-message protection is a separate optional layer** (TLS or a MAC per frame) and independent of the handshake.
