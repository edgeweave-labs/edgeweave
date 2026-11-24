# BLE bridge (`weave ble-bridge`)

The BLE bridge lets a device that speaks BorrowLink over Bluetooth Low Energy (GATT) join the Hub. The computer's own Bluetooth adapter
acts as the central; the bridge copies frames between the device and a TCP connection to the Hub. It only forwards frames. It runs no
BorrowLink session and never touches a key: the session, the HMAC authentication ([auth.md](auth.md)) and the capability announcement
all happen end to end between the device and the Hub.

```
device (GATT peripheral)  <--BLE-->  bridge on the host (BlueZ central)  <--TCP-->  Hub (LAN listener)
```

Implementation: `link/ble_bridge.py`. Tests: `tests/test_ble_bridge.py` and the other `tests/test_ble_*.py` files.

## How frames map

One GATT value is exactly one BorrowLink frame, and the characteristic decides the channel of the
[stream binding](stream-binding.md) record:

| GATT characteristic | Channel |
|---|---|
| Control | 0 |
| Reliable Data | 1 |
| Realtime Data | 2 (not used by the bridge, see Limits) |

Device to Hub: the bridge prefixes each value with the 3-byte record header (channel, length) and writes it to the TCP socket.
Hub to device: it removes the header and writes the frame into the characteristic of that channel. The UUIDs are the ones of
BorrowLink's PROTOCOL.md section 6 and live in one place, `link/ble_bridge.py`.

## Requirements

- The device runs firmware with the BorrowLink GATT adapter and advertises the BorrowLink service.
- The Hub has the **LAN listener** turned on (`weave hub --listen-lan <address>:<port>`), with a key for the device. A physical device
  always authenticates with HMAC; the Hub's local token listener would not accept it. See [auth.md](auth.md).
- A Bluetooth adapter and the BlueZ service (`bluetooth.service`) on the computer, and the system packages for Python D-Bus
  (`dbus-python`) and GObject (`pygobject`). `weave doctor` checks both and says how to install what is missing. These are
  system packages, so the Python that runs `weave` has to be able to import them.

## Pair once

BorrowLink requires a bonded and encrypted link, so the device must be paired before a session can start. Use the system tool
`bluetoothctl`:

```
bluetoothctl
scan on                       # wait for the device's BorrowLink advertisement and note the address
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
quit
```

The pairing is stored by the system (`/var/lib/bluetooth`) and survives restarts. The bridge has no pairing step of its own: an
unpaired device is refused with the commands above in the message. If connecting keeps failing, the usual reason is that the device
lost its side of the bond (for example after it was flashed again): `bluetoothctl remove <address>` and pair again.

The bridge also enforces the bond-to-identity rule of PROTOCOL.md section 5: on one bond only one `node_id` is accepted. If the
device's HELLO shows a different `node_id` than before, the bridge stops and says so instead of quietly connecting a different device.

## Run it

```
bin/weave ble-bridge AA:BB:CC:DD:EE:FF
bin/weave ble-bridge AA:BB:CC:DD:EE:FF --forever
```

| Option | Meaning |
|---|---|
| `device` | Bluetooth address of the device, in the form `AA:BB:CC:DD:EE:FF`. It must be paired. |
| `--scan-seconds N` | How long to wait for the advertisement (default 30). The bridge scans for the BorrowLink service only. |
| `--forever` | Stay running: when the GATT link drops, wait for the advertisement and connect again. Without it the bridge ends at the first disconnect. |
| `--hub-addr HOST:PORT` | The Hub's LAN listener. The default is `lan_host` and `lan_port` from the Hub connection file, which the Hub writes when started with `--listen-lan`. Without both, the bridge stops and explains. |
| `--hub-file FILE` | Another Hub connection file. |
| `--write-mode {request,command}` | How frames are written to the device, see below. Default `request`. |

Sequence: scan until the device's advertisement is actually heard, check that it is paired, connect, find the Control and Reliable
Data characteristics, acquire their notification and write channels, then forward frames until one side goes away. The TCP connection
to the Hub is opened on the first frame, not before. Ctrl-C or SIGTERM disconnects BLE and closes the Hub connection before exiting
(exit code 128 plus the signal number); a failure exits with code 1.

For a permanent setup, wrap `--forever` in a service of your init system, as for the Hub. The bridge serves one device at a time.

### Quiet logging while the device sleeps

A battery-powered device spends most of its time asleep and not advertising. With `--forever` the bridge keeps scanning, but it does not
print a line per attempt: it logs once when the advertisement is first missed (with the time), then a one-line summary every 30 minutes
(since when, how long, how many attempts), and one line when the advertisement is heard again (how long it was gone). To follow it, filter
the service log for those lines.

## One HELLO means one Hub connection

A BorrowLink link carries one session at a time. Each time the device sends HELLO, the bridge closes its previous connection to the Hub
and opens a new one for the new session. Otherwise a device that abandoned its last session without closing it would send its next
HELLO into the Hub's unfinished session, and leftover frames of the old session would leak into the new one.

If the Hub cannot be reached (it is restarting), the GATT link stays up. The bridge retries with a back-off (1 s, doubling up to 8 s),
drops the frames that arrive in the meantime (the device retries on its next round) and reports how many it dropped when the Hub is back.
If the Hub closes the connection of a session, GATT is not affected; the next HELLO opens a new connection.

## Write mode and pacing

PROTOCOL.md section 6 makes writes from the host to the device **Write With Response**, so the device paces the host with ATT responses.

- `--write-mode request` (default) does exactly that through BlueZ's `WriteValue` with `type=request`. When the device's receive queue is
  full and it answers with an error, the bridge waits about 20 ms and sends the same frame again, for up to 5 seconds. A frame is never
  lost. If the link is gone, or the device stays busy longer than that, the bridge treats it as a GATT disconnect (and reconnects with
  `--forever`).
- `--write-mode command` uses the file-descriptor based `AcquireWrite` of BlueZ, which can only do write-without-response. There is no pacing
  by the receiver, so a congested device silently loses frames and a reliable session then resets on the gap in `seq`. Use it only to compare
  behavior.

## Limits

- RELIABLE delivery only, like the stream binding. The Realtime characteristic is not subscribed.
- Only already paired devices.
- The frame size is bounded by the negotiated ATT MTU (a GATT value is at most MTU - 3 bytes). The session layer already splits to
  the peer's `max_rx_payload`; the bridge refuses (and reports) a frame that would not fit instead of truncating it.
- One device and one session at a time (BorrowLink v1 allows one session on one GATT link).
- The Hub side needs no changes: the bridge is an ordinary client of the Hub's LAN listener.

## Tests

The forwarding logic has unit tests that need no Bluetooth hardware:

```
/usr/bin/python3 -m unittest tests.test_ble_bridge
```

They cover frames arriving in pieces, round trips in both directions, reading the `node_id` from HELLO / ACCEPT, the MTU limit, the bond
refusal when the `node_id` changes, the address format, retry of busy writes and the advertisement log.

Checking it with a real device:

1. The device advertises, and `bluetoothctl scan on` shows the BorrowLink service.
2. After pairing, run the bridge. The Hub's capability pool lists the device, announced exactly like a Wi-Fi device.
3. Data from the device is readable through the Hub (for example in the workbench), and a large scene is accepted in one `show`.
4. Switch Bluetooth off and on: the bridge reports the GATT disconnect and exits with a non-zero code (or, with `--forever`, connects
   again).
