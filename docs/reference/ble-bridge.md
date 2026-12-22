# BLE bridge (`weave ble-bridge`)

The BLE bridge lets devices that speak BorrowLink over Bluetooth Low Energy (GATT) join the Hub. The computer's own Bluetooth adapter
acts as the central; the bridge copies frames between each device and a TCP connection to the Hub. It only forwards frames. It runs no
BorrowLink session and never touches a key: the session, the HMAC authentication ([auth.md](auth.md)) and the capability announcement
all happen end to end between the device and the Hub.

```
device (GATT peripheral)  <--BLE-->  bridge on the host (BlueZ central)  <--TCP-->  Hub (LAN listener)
```

The same link carries two kinds of sessions one after the other: the device's Message session (it joins the Hub, announces, serves apps) and, when it has no
network of its own, an HTTP-profile session for each request it wants carried out ([borrow-http.md](borrow-http.md)). The bridge does not tell them apart: every HELLO
opens a new Hub connection (see below).

Implementation: `link/ble_bridge.py` (one device) and `link/ble_bridges.py` (all of them). Tests: `tests/test_ble_bridge.py`, `tests/test_ble_bridges.py` and the other
`tests/test_ble_*.py` files.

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

## Which devices: the Hub's list

The Hub's device list is the one place that says which devices the bridge serves. A device is in it when it has a Bluetooth address:

```
bin/weave device ble metalio-1 AA:BB:CC:DD:EE:FF      # record the address (the device has to be paired first, above)
bin/weave device ble metalio-1                        # no address: the bridge stops serving it
bin/weave device show metalio-1                       # shows it
```

`weave ble-bridge` without an address reads the list from the Hub (`hub.devices.list`, over the Hub connection file) and serves every device that has an address; it reads the list again
about every 30 seconds, so adding or removing an address needs no restart. When the Hub cannot be asked (it is restarting) the devices already served keep being served, and the bridge says so once.
The address is the device's Bluetooth address, not its id: the id is what the device announces to the Hub (and has its key under), the address is only how the host's Bluetooth reaches it.

```
bin/weave ble-bridge                                  # every device of the Hub's list that has an address; keeps running
bin/weave ble-bridge AA:BB:CC:DD:EE:FF [--forever]    # one device, as before (no list needed)
```

### Several devices: one process, one thread per device

Waiting for a battery device's advertisement and connecting to it take seconds to half a minute and block, and the devices do not wake together. So the bridge is **one process with one worker
thread per device**, and each worker has its **own D-Bus connection** (`dbus.SystemBus(private=True)`):

- BlueZ counts a scan per D-Bus client. A worker that stops its scan, or whose connection is closed, never stops another worker's scan, and nothing has to be shared between workers (no scan
  reference counting of our own).
- A slow wait or connect of one device never holds up another: each worker is the per-device bridge described below, unchanged.
- One process is one thing to supervise (`edgeweave-ble-bridge.service`) however many devices there are; one process per device would need a unit per device and a copy of the list logic in the init system.

The supervisor makes the set of workers match the list: a worker starts for a device that got an address, stops cleanly (Disconnect, the Hub connection closed, its D-Bus connection closed) for a device
that lost it or was removed, and is replaced when the address changed. `SIGTERM` or Ctrl-C stops every worker cleanly before the process exits (code 0: a stop that was asked for is not a failure). A worker that has to give up for a
reason a retry cannot fix (the device is not paired, another node id behind the same bond) is reported **once, by the device's name**, and stays stopped until its address changes or it leaves the list;
the others go on. An unexpected error in one worker restarts that worker after a pause and nothing else. Every line a worker prints starts with `[device id]`.

### One device

```
bin/weave ble-bridge AA:BB:CC:DD:EE:FF
bin/weave ble-bridge AA:BB:CC:DD:EE:FF --forever
```

| Option | Meaning |
|---|---|
| `device` | Bluetooth address of the device, in the form `AA:BB:CC:DD:EE:FF`. It must be paired. Without it the bridge serves the devices of the Hub's list (above) and always keeps running. |
| `--scan-seconds N` | How long to wait for the advertisement (default 30). The bridge scans for the BorrowLink service only. |
| `--forever` | Stay running: when the GATT link drops, wait for the advertisement and connect again. Without it the bridge ends at the first disconnect. |
| `--hub-addr HOST:PORT` | The Hub's LAN listener. The default is `lan_host` and `lan_port` from the Hub connection file, which the Hub writes when started with `--listen-lan`. Without both, the bridge stops and explains. |
| `--hub-file FILE` | Another Hub connection file. |
| `--write-mode {request,command}` | How frames are written to the device, see below. Default `request`. |

Sequence: scan until the device's advertisement is actually heard, check that it is paired, connect, find the Control and Reliable
Data characteristics, acquire their notification and write channels, then forward frames until one side goes away. The TCP connection
to the Hub is opened on the first frame, not before. Ctrl-C or SIGTERM disconnects BLE and closes the Hub connection before exiting
(exit code 0); a failure exits with code 1.

For a permanent setup, run `weave ble-bridge` (all devices of the list) as a service next to the Hub: [`weave-ble-bridge.service.example`](weave-ble-bridge.service.example) is a systemd user unit that stops
and starts with the Hub ([services that belong to the Hub](production-hub.md#services-that-belong-to-the-hub)).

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
- One session at a time per device (BorrowLink v1 allows one session on one GATT link); a device with a Message session open and a request to carry out ends one before it starts the other.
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

## A device reports its own address

A device whose manifest carries the optional `ble` field (its Bluetooth address) is recorded by the Hub as served by the bridge, with no `weave device ble`:
the address is normalised and written into the device's record (`ble_source: device`), and the bridge starts a worker on its next read of the list. A device
whose manifest has no `ble` (older firmware) leaves its record untouched. An empty or blank `ble` means "I use Bluetooth but have no address to give":
the device is recorded as declared but unregistered (`ble_problem` code `no_address`, and the list shows the hint); an address the device reported earlier is dropped,
while an address typed with `weave device ble` is left untouched and raises no problem. The same one-address-one-device check as for typed addresses applies; a taken or
malformed address is not written and the device's `ble_problem` says why (`address_taken`, `bad_address`, or `no_address` when it reported once and has none now).
If a typed address differs from the reported one, the reported one wins and the typed one stays visible as `ble_manual`.
A device that has never been on Wi-Fi cannot report anything: it still has to be paired first.
