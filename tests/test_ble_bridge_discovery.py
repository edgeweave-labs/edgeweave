"""Acceptance tests for BleBridge discovery handling (BlueZ InProgress error)."""
import unittest

from link import ble_bridge as bb


class _FakeDbus:
    @staticmethod
    def Dictionary(d, signature=None):
        return d


class _FakeRoot:
    def __init__(self, objects):
        self._objects = objects

    def GetManagedObjects(self, dbus_interface=None):
        return self._objects


class _FakeAdapter:
    def __init__(self, exc):
        self._exc = exc
        self.stopped = False

    def SetDiscoveryFilter(self, filt, dbus_interface=None):
        pass

    def StartDiscovery(self, dbus_interface=None):
        raise self._exc

    def StopDiscovery(self, dbus_interface=None):
        self.stopped = True


class _FakeBus:
    def __init__(self, adapter_path, adapter_obj, objects):
        self._adapter_path = adapter_path
        self._adapter_obj = adapter_obj
        self._objects = objects

    def get_object(self, service, path):
        if path == "/":
            return _FakeRoot(self._objects)
        if path == self._adapter_path:
            return self._adapter_obj
        raise KeyError(path)


class DiscoveryInProgressTest(unittest.TestCase):
    def test_start_discovery_in_progress_continues_to_wait_for_device(self):
        addr = "AA:BB:CC:DD:EE:FF"
        adapter_path = "/org/bluez/hci0"
        dev_path = adapter_path + "/dev_" + addr.replace(":", "_")
        objects = {
            adapter_path: {"org.bluez.Adapter1": {}},
            dev_path: {"org.bluez.Device1": {"Connected": False}},
        }
        adapter = _FakeAdapter(Exception("org.bluez.Error.InProgress: Operation already in progress"))
        bridge = bb.Bridge(addr, "127.0.0.1", 0, scan_seconds=0)
        bridge._bus = _FakeBus(adapter_path, adapter, objects)

        # InProgress means BlueZ is already scanning: _run_on_bus must proceed to _wait_advertising
        # (which raises NoAdvertError when scan_seconds=0), not fail with BridgeError on StartDiscovery.
        try:
            with self.assertRaises(bb.NoAdvertError):
                bridge._run_on_bus(_FakeDbus)
        except bb.BridgeError as e:
            self.fail(f"StartDiscovery InProgress should not abort scan: {e}")
        self.assertTrue(adapter.stopped)

    def test_start_discovery_other_error_still_raises_bridge_error(self):
        addr = "AA:BB:CC:DD:EE:FF"
        adapter_path = "/org/bluez/hci0"
        objects = {adapter_path: {"org.bluez.Adapter1": {}}}
        adapter = _FakeAdapter(Exception("org.bluez.Error.NotReady: Resource Not Ready"))
        bridge = bb.Bridge(addr, "127.0.0.1", 0, scan_seconds=0)
        bridge._bus = _FakeBus(adapter_path, adapter, objects)

        with self.assertRaises(bb.BridgeError):
            bridge._run_on_bus(_FakeDbus)


if __name__ == "__main__":
    unittest.main()
