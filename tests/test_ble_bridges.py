"""The BLE bridge for every device of the Hub's list (link/ble_bridges.py): which devices, one worker each, one failing worker does not stop another, a clean stop.
No Bluetooth and no D-Bus: the workers run fake bridges, and the one real Bridge in here has a fake bus."""
import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import ble_bridge as bb
from link import ble_bridges as bs

A1, A2, A3 = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EE:03"


class FakeBridge:
    """Stands for a Bridge: runs until it is told to stop, or raises what the test asked for."""

    def __init__(self, name, addr, stop, script=None):
        self.name, self.addr, self.stop, self.script = name, addr, stop, script
        self.runs, self.closed, self.running = 0, 0, threading.Event()

    def run_forever(self):
        self.runs += 1
        if self.script:
            raise self.script.pop(0)
        self.running.set()
        self.stop.wait()
        raise bb.BridgeStopped("stop")

    def shutdown(self):
        self.closed += 1


class Rig:
    def __init__(self, scripts=None):
        self.bridges, self.said, self.listing, self.scripts = [], [], {}, scripts or {}
        self.sup = bs.Supervisor(self.read, self.make, log=self.said.append, interval=0.05)

    def read(self):
        if isinstance(self.listing, Exception):
            raise self.listing
        return dict(self.listing)

    def make(self, name, addr, stop):
        b = FakeBridge(name, addr, stop, self.scripts.get(name))
        self.bridges.append(b)
        return b

    def of(self, name):
        return [b for b in self.bridges if b.name == name]

    def wait(self, cond, seconds=3.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.01)
        return False


class ListReading(unittest.TestCase):
    def test_only_devices_with_an_address_and_a_good_one(self):
        listing = {"devices": [{"name": "a", "ble": "aa:bb:cc:dd:ee:01"}, {"name": "b", "ble": None}, {"name": "c"}, {"name": "d", "ble": "nonsense"},
                               {"name": "e", "ble": A2}], "removed": []}
        self.assertEqual(bs.devices_of(listing), {"a": A1, "e": A2})
        self.assertEqual(bs.devices_of({}), {})
        self.assertEqual(bs.devices_of(None), {})

    def test_the_hubs_own_list_is_what_the_bridge_reads(self):
        from tests.test_hub_devices import DevEnv
        from tests.support_deploy import EPAPER, TOKEN

        async def go():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.dev("ble", node="e1", address="aa:bb:cc:dd:ee:09")
                with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                    path = Path(d) / "hub.json"
                    path.write_text(json.dumps({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN, "pid": os.getpid()}))
                    listing, info = await asyncio.to_thread(bs.hub_listing, str(path))
                    self.assertEqual(info["port"], env.hub.port)
                    self.assertEqual(bs.devices_of(listing), {"e1": "AA:BB:CC:DD:EE:09"})
                    await env.dev("ble", node="e1", address="")
                    listing, _ = await asyncio.to_thread(bs.hub_listing, str(path))
                    self.assertEqual(bs.devices_of(listing), {})
        asyncio.run(asyncio.wait_for(go(), 60))


class Reconcile(unittest.TestCase):
    def test_workers_follow_the_list(self):
        r = Rig()
        r.listing = {"a": A1, "b": A2}
        self.assertTrue(r.sup.poll())
        self.assertEqual(sorted(r.sup.workers), ["a", "b"])
        self.assertTrue(r.wait(lambda: all(b.running.is_set() for b in r.bridges)))
        # c arrives, a goes, b keeps running untouched
        b_before = r.of("b")[0]
        r.listing = {"b": A2, "c": A3}
        r.sup.poll()
        self.assertEqual(sorted(r.sup.workers), ["b", "c"])
        self.assertEqual(r.of("b"), [b_before])
        self.assertTrue(r.wait(lambda: r.of("a")[0].closed == 1))              # a was stopped and its own D-Bus connection closed
        self.assertFalse(r.sup.workers["b"].thread.name == "ble-a")
        self.assertTrue(r.wait(lambda: r.of("c")[0].running.is_set()))
        r.sup.stop_all()
        self.assertTrue(all(b.closed == 1 for b in r.bridges))

    def test_a_changed_address_replaces_the_worker(self):
        r = Rig()
        r.listing = {"a": A1}
        r.sup.poll()
        self.assertTrue(r.wait(lambda: r.of("a")[0].running.is_set()))
        r.listing = {"a": A2}
        r.sup.poll()
        self.assertEqual([b.addr for b in r.of("a")], [A1, A2])
        self.assertTrue(r.wait(lambda: r.of("a")[0].closed == 1 and r.of("a")[1].running.is_set()))
        self.assertTrue(any("%s → %s" % (A1, A2) in m for m in r.said))
        r.sup.stop_all()

    def test_nothing_changes_when_the_list_does_not(self):
        r = Rig()
        r.listing = {"a": A1}
        r.sup.poll()
        r.sup.poll()
        r.sup.poll()
        self.assertEqual(len(r.bridges), 1)
        r.sup.stop_all()

    def test_a_hub_that_cannot_be_asked_changes_nothing_and_is_said_once(self):
        r = Rig()
        r.listing = {"a": A1}
        r.sup.poll()
        r.listing = OSError("down")
        for _ in range(5):
            self.assertFalse(r.sup.poll())
        self.assertEqual(sorted(r.sup.workers), ["a"])
        self.assertEqual(len([m for m in r.said if "讀不到" in m]), 1)
        r.listing = {"a": A1}
        r.sup.poll()
        self.assertEqual(len([m for m in r.said if "讀得到了" in m]), 1)
        self.assertEqual(len(r.bridges), 1)
        r.sup.stop_all()

    def test_a_device_whose_bridge_cannot_be_made_is_said_once_and_the_others_run(self):
        r = Rig()
        orig = r.make

        def make(name, addr, stop):
            if name == "bad":
                raise ValueError("no LAN listener")
            return orig(name, addr, stop)
        r.sup.make_bridge = make
        r.listing = {"bad": A1, "good": A2}
        for _ in range(3):
            r.sup.poll()
        self.assertEqual(sorted(r.sup.workers), ["good"])
        self.assertEqual(len([m for m in r.said if "開不起來" in m]), 1)
        r.sup.stop_all()


class Isolation(unittest.TestCase):
    def test_one_worker_giving_up_for_good_does_not_stop_the_others(self):
        r = Rig({"a": [bb.FatalBridgeError("還沒配對")]})
        r.listing = {"a": A1, "b": A2}
        r.sup.poll()
        self.assertTrue(r.wait(lambda: r.sup.workers["a"].fatal is not None))
        self.assertTrue(r.wait(lambda: r.of("b")[0].running.is_set()))
        self.assertEqual(len([m for m in r.said if m.startswith("[a] 停了")]), 1)          # reported once, by name
        self.assertTrue(r.wait(lambda: not r.sup.workers["a"].alive()))
        self.assertTrue(r.sup.workers["b"].alive())
        for _ in range(3):
            r.sup.poll()                                                                     # same address: it stays down, nothing is said again
        self.assertEqual(len(r.of("a")), 1)
        self.assertEqual(len([m for m in r.said if m.startswith("[a] 停了")]), 1)
        r.listing = {"a": A3, "b": A2}                                                       # a new address is a fresh start
        r.sup.poll()
        self.assertTrue(r.wait(lambda: len(r.of("a")) == 2 and r.of("a")[1].running.is_set()))
        r.sup.stop_all()

    def test_an_unexpected_error_in_one_worker_restarts_it_and_leaves_the_others(self):
        with mock.patch.object(bs, "CRASH_PAUSE_S", 0.05):
            r = Rig({"a": [RuntimeError("bug")]})
            r.listing = {"a": A1, "b": A2}
            r.sup.poll()
            self.assertTrue(r.wait(lambda: r.of("a")[0].runs >= 2 and r.of("a")[0].running.is_set()))
            self.assertTrue(r.of("b")[0].running.is_set())
            self.assertEqual(r.of("b")[0].runs, 1)
            self.assertTrue(any(m.startswith("[a] 出了預料之外的錯") for m in r.said))
            r.sup.stop_all()


class CleanStop(unittest.TestCase):
    def test_stop_all_stops_every_worker_and_closes_every_bridge(self):
        r = Rig()
        r.listing = {n: "AA:BB:CC:DD:EE:%02X" % i for i, n in enumerate("abcde")}
        r.sup.poll()
        self.assertTrue(r.wait(lambda: all(b.running.is_set() for b in r.bridges)))
        threads = [w.thread for w in r.sup.workers.values()]
        r.sup.stop_all()
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertTrue(all(b.closed == 1 for b in r.bridges))
        self.assertEqual(r.sup.workers, {})

    def test_run_polls_until_stopped(self):
        r = Rig()
        r.listing = {"a": A1}
        t = threading.Thread(target=r.sup.run)
        t.start()
        self.assertTrue(r.wait(lambda: r.bridges and r.bridges[0].running.is_set()))
        r.listing = {"a": A1, "b": A2}                       # picked up without a restart
        self.assertTrue(r.wait(lambda: len(r.bridges) == 2))
        r.sup.stop.set()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertTrue(all(b.closed == 1 for b in r.bridges))

    def test_a_signal_stops_all_and_that_is_not_a_failure(self):
        r = Rig()
        r.listing = {"a": A1, "b": A2}
        r.sup.poll()
        self.assertTrue(r.wait(lambda: all(b.running.is_set() for b in r.bridges)))
        sup = mock.Mock(wraps=r.sup)
        sup.run.side_effect = bb.Terminated(15)
        with mock.patch("builtins.print"):
            rc = bs.serve(supervisor=sup, install=lambda: {})
        self.assertEqual(rc, 0)                              # else a service manager notes every ordinary stop as failed
        self.assertTrue(r.wait(lambda: all(b.closed == 1 for b in r.bridges)))


class FakeDbusModule:
    class Dictionary(dict):
        def __init__(self, d=None, signature=None):
            super().__init__(d or {})

    Array = list
    Byte = int


class FakeBus:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class RealBridgeWithoutBluetooth(unittest.TestCase):
    """The per-device Bridge: a stop request ends the wait for the advertisement, and the bus is the bridge's own."""

    def _bridge(self, **kw):
        bus = FakeBus()
        b = bb.Bridge(A1, "127.0.0.1", 1, scan_seconds=60, bus_factory=lambda: bus, name="touchbar-1", **kw)
        b._adapter = lambda: "/org/bluez/hci0"
        b._find_device = lambda: (None, None)
        fake_adapter = mock.Mock()
        bus.get_object = lambda *a, **k: fake_adapter
        b.advert = bb.AdvertWatch(A1, log=lambda m: None)
        return b, bus

    def test_a_stop_request_ends_the_wait_for_the_advertisement_quickly(self):
        b, bus = self._bridge()
        with mock.patch.object(bb, "_need_dbus", return_value=FakeDbusModule):
            out = {}

            def go():
                try:
                    b.run_forever()
                except bb.BridgeStopped as e:
                    out["stopped"] = e
            t = threading.Thread(target=go)
            t.start()
            time.sleep(0.2)
            self.assertTrue(t.is_alive())                       # it is waiting for the advertisement
            t0 = time.monotonic()
            b.stop_event.set()
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertLess(time.monotonic() - t0, 2.0)
            self.assertIn("stopped", out)
            b.shutdown()
            self.assertEqual(bus.closed, 1)                      # its own bus, closed when the bridge is finished

    def test_lines_carry_the_devices_name(self):
        b, _bus = self._bridge()
        with mock.patch("builtins.print") as pr:
            b._say("hello")
        self.assertEqual(pr.call_args[0][0], "[touchbar-1] hello")
        unnamed = bb.Bridge(A1, "127.0.0.1", 1)
        with mock.patch("builtins.print") as pr:
            unnamed._say("hello")
        self.assertEqual(pr.call_args[0][0], "hello")

    def test_a_device_that_is_not_paired_stops_only_its_own_bridge(self):
        b, _bus = self._bridge()
        b._wait_advertising = lambda deadline: "/org/bluez/hci0/dev_AA"
        b._prop = lambda path, iface, name: False if name == "Paired" else None
        with mock.patch.object(bb, "_need_dbus", return_value=FakeDbusModule):
            with self.assertRaises(bb.FatalBridgeError):
                b.run_forever()


if __name__ == "__main__":
    unittest.main()
