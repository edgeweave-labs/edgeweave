"""The BLE bridge for every device of the Hub's list (`weave ble-bridge` without an address; docs/reference/ble-bridge.md).

One process, one worker thread per device. The Hub's device list is the one place that says which devices the bridge serves (a device has a Bluetooth address
there once `weave device ble <device> <address>` recorded it); the supervisor reads it about every 30 seconds and makes the set of workers match: a worker
starts for a device that got an address, stops (a clean Disconnect, the Hub connection closed) for a device that lost it or was removed, and is replaced when the address changed.

Why threads, and why each worker has a private D-Bus connection: waiting for a battery device's advertisement and connecting take seconds to half a minute, and they
block; a single loop would make every device wait for the slowest one. BlueZ counts a scan per D-Bus client, so a worker that stops its scan (or whose connection is
closed) never stops another worker's scan, and nothing has to be shared between the workers. Each worker is the existing per-device bridge (link/ble_bridge.py `Bridge`),
unchanged in what it does for its device, including the check that one bond keeps one node_id.

A worker that stops for a reason a retry cannot fix (not paired, another node_id behind the bond) is reported once, by the device's name, and stays stopped until the device's
address changes or the device leaves the list; the other workers go on. Anything else it hits is its own to retry, as for a single device.
"""
import asyncio
import threading
import time
import traceback

from link import ble_bridge as bb

LIST_INTERVAL_S = 30.0
STOP_WAIT_S = 20.0
CRASH_PAUSE_S = 10.0


def devices_of(listing):
    """{name: normalised address} of the devices in a `hub.devices.list` answer that have a Bluetooth address (one that cannot be read is left out)."""
    out = {}
    for d in (listing or {}).get("devices", []):
        raw = d.get("ble")
        if not raw:
            continue
        try:
            out[d["name"]] = bb.norm_addr(raw)
        except (ValueError, KeyError):
            continue
    return out


class Worker:
    """One device: a thread that runs its bridge until it is told to stop or has to give up."""

    def __init__(self, name, addr, make_bridge, log):
        self.name, self.addr, self.log = name, addr, log
        self.stop = threading.Event()
        self.bridge = make_bridge(name, addr, self.stop)
        self.fatal = None                  # the reason it gave up, once
        self.thread = threading.Thread(target=self._main, name="ble-" + name, daemon=True)

    def start(self):
        self.thread.start()

    def alive(self):
        return self.thread.is_alive()

    def _main(self):
        try:
            while not self.stop.is_set():
                try:
                    self.bridge.run_forever()
                    return
                except bb.BridgeStopped:
                    return
                except bb.FatalBridgeError as e:
                    self.fatal = str(e)
                    self.log("[%s] 停了，不會自己重試：%s" % (self.name, e))
                    return
                except Exception:  # noqa: BLE001  a bug in one device's bridge must not take the others down; it starts again after a pause
                    self.log("[%s] 出了預料之外的錯，%d 秒後重來：%s" % (self.name, int(CRASH_PAUSE_S), traceback.format_exc().strip().splitlines()[-1]))
                    if self.stop.wait(CRASH_PAUSE_S):
                        return
        finally:
            self.bridge.shutdown()          # the worker's own D-Bus connection goes with it

    def halt(self, timeout=STOP_WAIT_S):
        self.stop.set()
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(timeout)
        return not self.thread.is_alive()


class Supervisor:
    def __init__(self, read_devices, make_bridge, log=None, interval=LIST_INTERVAL_S):
        """read_devices() -> {name: address}, or raises when the Hub cannot be asked. make_bridge(name, address, stop_event) -> a Bridge."""
        self.read_devices, self.make_bridge = read_devices, make_bridge
        self.log = log or (lambda m: print(m, flush=True))
        self.interval = interval
        self.workers = {}                  # name -> Worker
        self._cannot = {}                  # name -> (address, reason) of a device whose bridge could not even be made (said once)
        self.stop = threading.Event()
        self._hub_ok = None                # whether the last read worked (one line per change, not one per try)

    def reconcile(self, wanted):
        """Make the workers match {name: address}: stop what is not wanted (or changed), start what is missing. A worker that gave up for good stays down while its address is the same."""
        for name, w in list(self.workers.items()):
            if wanted.get(name) != w.addr:
                self.log("[%s] %s" % (name, "不再由藍牙橋服務" if name not in wanted else "藍牙位址換了：%s → %s" % (w.addr, wanted[name])))
                w.halt()
                del self.workers[name]
        for name in [n for n in self._cannot if n not in wanted]:
            del self._cannot[name]
        for name, addr in sorted(wanted.items()):
            if name in self.workers:
                continue
            try:
                w = Worker(name, addr, self.make_bridge, self.log)
            except Exception as e:  # noqa: BLE001  e.g. the Hub has no LAN listener to connect to: said once per device and address, tried again next time
                if self._cannot.get(name) != (addr, str(e)):
                    self._cannot[name] = (addr, str(e))
                    self.log("[%s] 開不起來：%s" % (name, e))
                continue
            self._cannot.pop(name, None)
            self.log("[%s] 開始服務，藍牙位址 %s" % (name, addr))
            self.workers[name] = w
            w.start()

    def poll(self):
        """One read of the Hub's list and a reconcile. When the Hub cannot be asked the workers stay as they are."""
        try:
            wanted = self.read_devices()
        except Exception as e:  # noqa: BLE001  the Hub is restarting or gone: keep serving what is being served
            if self._hub_ok is not False:
                self.log("讀不到 Hub 的裝置清單（%s）；已經在服務的照舊，之後每 %d 秒再試一次。" % (e.__class__.__name__, int(self.interval)))
            self._hub_ok = False
            return False
        if self._hub_ok is False:
            self.log("Hub 的裝置清單讀得到了。")
        self._hub_ok = True
        self.reconcile(wanted)
        return True

    def run(self):
        """Until stop is set: poll, wait `interval`. The workers are stopped (cleanly) on the way out."""
        try:
            while not self.stop.is_set():
                self.poll()
                if self.stop.wait(self.interval):
                    break
        finally:
            self.stop_all()

    def stop_all(self):
        ws = list(self.workers.values())
        for w in ws:
            w.stop.set()
        for w in ws:
            w.halt()
        self.workers.clear()


def hub_listing(hub_file=None):
    """The Hub's `hub.devices.list` over the Hub connection file (read every time: a restarted Hub has a new token)."""
    from cli import hubfile

    async def go():
        info = hubfile.read(hub_file) if hub_file else hubfile.read()
        c = await hubfile.tool_client(info)
        try:
            return await c.rpc(c.hub_id, "devices", "list", {}, timeout=30.0), info
        finally:
            await c.close()
    return asyncio.run(go())


def serve(hub_file=None, hub_addr=None, scan_seconds=30, write_mode="request", interval=LIST_INTERVAL_S, install=bb.install_stop_handlers, supervisor=None):
    """`weave ble-bridge` without an address. Returns the exit code (128 + the signal that stopped it, as for a single device)."""
    latest = {}

    def read():
        listing, info = hub_listing(hub_file)
        latest["info"] = info
        return devices_of(listing)

    def make(name, addr, stop):
        host, port = bb.hub_target(latest["info"], hub_addr)
        return bb.Bridge(addr, host, port, scan_seconds=scan_seconds, write_mode=write_mode, name=name, stop=stop)

    sup = supervisor or Supervisor(read, make, interval=interval)
    old = install()
    try:
        sup.run()
    except bb.Terminated as t:
        sup.stop_all()
        print("收到訊號 %d：所有裝置都已斷開 BLE 連線並關閉 Hub 連線，結束。" % t.signum, flush=True)
        return 128 + t.signum
    finally:
        for sig_, h in (old or {}).items():
            try:
                bb.signal.signal(sig_, h)
            except (ValueError, OSError, TypeError):
                pass
    return 0
