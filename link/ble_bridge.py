"""Host 端的 BLE 橋：host（BlueZ 中央）<-> ESP32 節點（GATT 周邊）<-> Hub（TCP）。

BorrowLink 的 GATT 承載（見 BorrowLink PROTOCOL.md §6–8）：一個 service、三個
characteristic（Control／Reliable Data／Realtime Data），每個 value 恰好一個
frame（seq 2 bytes＋opcode 1 byte＋payload），ATT_MTU 決定上限。

這座橋只是位元組搬運工，不跑 session、不碰金鑰：
- GATT -> Hub：characteristic 決定 channel（0 Control、1 Reliable、2 Realtime），
  前面加上 stream binding 的 channel(1)＋length(2, big-endian) 送進 Hub 的 TCP。
- Hub -> GATT：把 stream 的 channel 拿掉，整幀寫進對應的 characteristic。
- session（HELLO／ACCEPT／seq／RESET）與宣告認證由兩端的 BorrowLink 實作
  自己談，橋不解讀——唯一的例外是 bond↔node_id 綁定檢查（PROTOCOL.md §5：
  同一個 bond 上換了 node_id 必須拒絕），那只要讀 HELLO／ACCEPT 的固定欄位。

用法：先用 bluetoothctl 和裝置配對（bonded＋encrypted 是連線前提），再跑
`bin/weave ble-bridge <藍牙位址>`。預設只做 RELIABLE（和 stream binding 一樣）。
"""
import os
import re
import select
import socket
import struct
import time

# BorrowLink GATT（PROTOCOL.md §6）。UUID 只有這一份，不要抄去別的地方。
SERVICE_UUID = "8767bac8-7f7d-4dfa-aae2-f24e1785091e"
CONTROL_UUID = "2558681a-40d2-4932-90bc-1dd18b5871ec"
RELIABLE_UUID = "b809c14e-36ed-4d47-8df7-6da79e181b19"
REALTIME_UUID = "c4f31099-2dfa-452a-8024-5f8f7c885e4f"

# stream binding 的 channel（docs/stream-binding.md）<-> GATT characteristic。
CHANNEL_UUID = {0: CONTROL_UUID, 1: RELIABLE_UUID, 2: REALTIME_UUID}
UUID_CHANNEL = {v: k for k, v in CHANNEL_UUID.items()}

# opcode（PROTOCOL.md §7）。
OP_HELLO = 0x10
OP_ACCEPT = 0x11

# HELLO payload 15 bytes：version(1) profile(1) delivery(1) xid(2) node_id(8) max_rx(2)。
# ACCEPT payload 14 bytes：version(1) delivery(1) xid(2) node_id(8) max_rx(2)。
_HELLO_LEN = 15
_ACCEPT_LEN = 14
_NODE_ID_OFF = {"hello": 5, "accept": 4}


def split_stream(buf):
    """stream binding 位元組流切成整幀：[(channel, frame_bytes)]＋剩下的不完整尾巴。

    frame_bytes 是不含 channel 與長度欄位的 BorrowLink frame（seq＋opcode＋payload），
    剛好是一個 GATT value 的內容。
    """
    frames = []
    off = 0
    n = len(buf)
    while n - off >= 3:
        channel = buf[off]
        (length,) = struct.unpack_from(">H", buf, off + 1)
        if n - off - 3 < length:
            break
        frames.append((channel, bytes(buf[off + 3:off + 3 + length])))
        off += 3 + length
    return frames, bytes(buf[off:])


def gatt_to_stream(uuid, value):
    """一個 GATT value -> stream binding 的一幀（channel＋長度＋內容）。"""
    channel = UUID_CHANNEL[uuid.lower()]
    return bytes([channel]) + struct.pack(">H", len(value)) + bytes(value)


def stream_to_gatt(channel, frame):
    """一幀 stream 內容 -> (characteristic UUID, value)。value 就是 frame 本身。"""
    return CHANNEL_UUID[channel], bytes(frame)


def parse_node_id(opcode, payload):
    """HELLO／ACCEPT payload 裡的 node_id（綁定檢查用）。不是這兩種就回 None。"""
    if opcode == OP_HELLO and len(payload) == _HELLO_LEN:
        off = _NODE_ID_OFF["hello"]
    elif opcode == OP_ACCEPT and len(payload) == _ACCEPT_LEN:
        off = _NODE_ID_OFF["accept"]
    else:
        return None
    (node_id,) = struct.unpack_from(">Q", payload, off)
    return node_id if node_id != 0 else None


def frame_opcode(frame):
    """BorrowLink frame（seq 2＋opcode 1＋payload）的 opcode；太短回 None。"""
    if len(frame) < 3:
        return None
    return frame[2]


def check_fit(mtu, frame_len):
    """這個 frame 用一次 GATT 寫入送不送得下（value 上限 ATT_MTU - 3，frame 自帶 3 bytes 標頭）。

    回 (ok, 上限)。session 層本來就照對方 max_rx（<= ATT_MTU - 6）切 frame，
    這裡只是最後一道檢查：不合就拒收並報出來，不要靜靜截斷。
    """
    limit = mtu - 3
    return frame_len <= limit, limit


class BondBinding:
    """同一個 BLE bond 上只認同一個 node_id（PROTOCOL.md §5）：換了就拒絕。"""

    def __init__(self):
        self.node_id = None

    def check(self, opcode, payload):
        """回 (ok, node_id_or_None)：不是 HELLO／ACCEPT 就不檢查（ok=True）。"""
        nid = parse_node_id(opcode, payload)
        if nid is None:
            return True, None
        if self.node_id is None:
            self.node_id = nid
            return True, nid
        return self.node_id == nid, nid


def norm_uuid(u):
    return str(u).lower()


def norm_addr(a):
    a = str(a).strip().upper()
    if not re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", a):
        raise ValueError("藍牙位址要是 AA:BB:CC:DD:EE:FF 的樣子：%r" % a)
    return a


class BridgeError(Exception):
    pass


SERVICE_UUID_L = SERVICE_UUID.lower()


def _need_dbus():
    try:
        import dbus
        return dbus
    except ImportError as e:
        raise BridgeError("缺 dbus-python（/usr/bin/python3 要能 import dbus）：它是系統套件，這台應該本來就有") from e


class Bridge:
    """BlueZ 中央＋Hub TCP 之間的位元組橋。跑起來就不停，直到其中一邊斷線。

    一定要是已經配對過的裝置（先用 bluetoothctl pair 好；見 docs/ble-bridge.md）。
    """

    def __init__(self, addr, hub_host, hub_port, scan_seconds=30, connect_timeout=30):
        self.addr = norm_addr(addr)
        self.hub_host = hub_host
        self.hub_port = hub_port
        self.scan_seconds = scan_seconds
        self.connect_timeout = connect_timeout
        self.binding = BondBinding()
        self._bus = None
        self._notify_fds = {}      # uuid -> os fd
        self._write_fds = {}       # uuid -> (os fd, mtu)
        self._sock = None

    # ---- BlueZ 小工具（全部同步呼叫，不需要主迴圈）

    def _objects(self):
        om = self._bus.get_object("org.bluez", "/")
        return om.GetManagedObjects(dbus_interface="org.freedesktop.DBus.ObjectManager")

    def _prop(self, path, iface, name):
        obj = self._bus.get_object("org.bluez", path)
        return obj.Get(iface, name, dbus_interface="org.freedesktop.DBus.Properties")

    def _adapter(self):
        for path, ifs in self._objects().items():
            if "org.bluez.Adapter1" in ifs:
                return path
        raise BridgeError("找不到藍牙適配器（BlueZ 有在跑嗎？看 bluetooth.service）")

    def _find_device(self):
        want = self.addr.replace(":", "_")
        for path, ifs in self._objects().items():
            if "org.bluez.Device1" in ifs and path.endswith("/dev_" + want):
                return path
        return None

    def _wait_device(self, deadline):
        while time.monotonic() < deadline:
            p = self._find_device()
            if p is not None:
                return p
            time.sleep(1.0)
        raise BridgeError("掃不到 %s（%d 秒）：裝置有開廣播嗎？位址對嗎？（bluetoothctl 裡 scan on 看看）"
                          % (self.addr, self.scan_seconds))

    def _wait_prop(self, path, iface, name, want=True, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if bool(self._prop(path, iface, name)) == want:
                    return
            except Exception:  # noqa: BLE001 — 物件還沒出現就繼續等
                pass
            time.sleep(0.5)
        raise BridgeError("%s 的 %s 等不到 %r（%d 秒超時）" % (path, name, want, timeout))

    def _acquire(self, char_path, how):
        dbus = _need_dbus()
        obj = self._bus.get_object("org.bluez", char_path)
        fn = obj.get_dbus_method("AcquireNotify" if how == "notify" else "AcquireWrite",
                                 "org.bluez.GattCharacteristic1")
        fd, mtu = fn(dbus.Dictionary({}, signature="sv"))
        return fd.take(), int(mtu)

    # ---- 主流程

    def run(self):
        dbus = _need_dbus()
        self._bus = dbus.SystemBus()
        adapter = self._adapter()
        ad = self._bus.get_object("org.bluez", adapter)
        ad.SetDiscoveryFilter(dbus.Dictionary({"Transport": "le", "UUIDs": [SERVICE_UUID_L]},
                                              signature="sv"),
                              dbus_interface="org.bluez.Adapter1")
        try:
            ad.StartDiscovery(dbus_interface="org.bluez.Adapter1")
        except Exception as e:  # noqa: BLE001 — 已經在掃描也沒關係
            if "In Progress" not in str(e) and "Already" not in str(e):
                raise BridgeError("開始掃描失敗：%s" % e) from e
        try:
            dev = self._wait_device(time.monotonic() + self.scan_seconds)
        finally:
            try:
                ad.StopDiscovery(dbus_interface="org.bluez.Adapter1")
            except Exception:  # noqa: BLE001
                pass
        paired = bool(self._prop(dev, "org.bluez.Device1", "Paired"))
        if not paired:
            raise BridgeError(
                "還沒和 %s 配對（bonded＋encrypted 是連線前提）。先配對：\n"
                "  bluetoothctl → scan on → pair %s → trust %s → quit\n"
                "配好再跑一次。" % (self.addr, self.addr, self.addr))
        dobj = self._bus.get_object("org.bluez", dev)
        try:
            if not bool(self._prop(dev, "org.bluez.Device1", "Connected")):
                dobj.Connect(dbus_interface="org.bluez.Device1")
        except Exception as e:  # noqa: BLE001
            raise BridgeError("連線失敗：%s（bond 還在嗎？bluetoothctl 裡 info %s 看看）" % (e, self.addr)) from e
        self._wait_prop(dev, "org.bluez.Device1", "ServicesResolved", True, self.connect_timeout)

        chars = {}
        for path, ifs in self._objects().items():
            if "org.bluez.GattCharacteristic1" not in ifs:
                continue
            uuid = str(ifs["org.bluez.GattCharacteristic1"].get("UUID", "")).lower()
            if uuid in UUID_CHANNEL:
                chars[uuid] = path
        for need in (CONTROL_UUID.lower(), RELIABLE_UUID.lower()):
            if need not in chars:
                raise BridgeError("裝置上找不到 BorrowLink characteristic %s：它是 BorrowLink 節點嗎？" % need)
        for uuid in (CONTROL_UUID.lower(), RELIABLE_UUID.lower()):
            fd, _m = self._acquire(chars[uuid], "notify")
            self._notify_fds[uuid] = fd
        for uuid in (CONTROL_UUID.lower(), RELIABLE_UUID.lower()):
            fd, mtu = self._acquire(chars[uuid], "write")
            self._write_fds[uuid] = (fd, mtu)
        cw, rw = self._write_fds[CONTROL_UUID.lower()][1], self._write_fds[RELIABLE_UUID.lower()][1]
        print("已接上 %s（GATT MTU：control %d、reliable %d）。正在連 Hub %s:%d…" % (
            self.addr, cw, rw, self.hub_host, self.hub_port), flush=True)

        self._sock = socket.create_connection((self.hub_host, self.hub_port), timeout=15)
        self._sock.setblocking(True)
        print("兩邊都通了，開始轉框。Ctrl-C 結束（結束會斷開 GATT）。", flush=True)
        buf = bytearray()
        try:
            while True:
                r, _, _ = select.select([self._sock] + list(self._notify_fds.values()), [], [], 60.0)
                for f in r:
                    if f is self._sock:
                        data = self._sock.recv(65536)
                        if not data:
                            raise BridgeError("Hub 那邊斷線了")
                        buf += data
                        frames, rest = split_stream(buf)
                        buf = bytearray(rest)
                        for channel, frame in frames:
                            self._send_gatt(channel, frame)
                    else:
                        uuid = next(u for u, fd in self._notify_fds.items() if fd == f)
                        try:
                            value = os.read(f, 4096)
                        except OSError as e:
                            raise BridgeError("GATT 斷線了（%s）" % e) from e
                        if not value:
                            raise BridgeError("GATT 斷線了（裝置走遠或睡著了）")
                        self._send_tcp(uuid, value)
        finally:
            self._close()

    def _send_gatt(self, channel, frame):
        try:
            uuid = CHANNEL_UUID[channel]
        except KeyError:
            raise BridgeError("stream 那邊來了不認得的 channel %r" % (channel,)) from None
        wfd, mtu = self._write_fds[uuid]
        ok, limit = check_fit(mtu, len(frame))
        if not ok:
            raise BridgeError("frame %d bytes 超過 GATT 上限 %d（MTU %d）：session 層沒照 max_rx 切" % (len(frame), limit, mtu))
        self._check_bond(frame)
        os.write(wfd, frame)

    def _send_tcp(self, uuid, value):
        self._check_bond(value)
        self._sock.sendall(gatt_to_stream(uuid, value))

    def _check_bond(self, frame):
        op = frame_opcode(frame)
        if op is None:
            return
        ok, nid = self.binding.check(op, frame[3:])
        if not ok:
            raise BridgeError("同一個 bond 上出現不同的 node_id（舊 %s，新 %s）：拒絕，可能是裝置被換掉了" % (
                self.binding.node_id, nid))

    def _close(self):
        for fd in list(self._notify_fds.values()) + [w for w, _ in self._write_fds.values()]:
            try:
                os.close(fd)
            except OSError:
                pass
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


def main(argv=None):
    """bin/weave ble-bridge 的進入點（只做參數與錯誤訊息，邏輯全在上面，測試不碰這裡）。"""
    import argparse
    import sys
    import traceback
    p = argparse.ArgumentParser(prog="weave ble-bridge",
                                description="Host 端的 BLE 橋：把 BorrowLink GATT 節點接到 Hub（只轉框，不跑 session）。")
    p.add_argument("device", help="裝置的藍牙位址（AA:BB:CC:DD:EE:FF；要先配對好）")
    p.add_argument("--hub-file", default=None, help="Hub 連線檔（預設和 sim 一樣）")
    p.add_argument("--scan-seconds", type=int, default=30, help="等廣播出現最多幾秒")
    a = p.parse_args(argv)
    try:
        from cli import hubfile
        info = hubfile.read(a.hub_file) if a.hub_file else hubfile.read()
    except Exception as e:  # noqa: BLE001
        print("讀不到 Hub 連線檔：%s" % e, file=sys.stderr)
        return 1
    try:
        addr = norm_addr(a.device)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    try:
        Bridge(addr, info["host"], info["port"], scan_seconds=a.scan_seconds).run()
    except BridgeError as e:
        print("停了：%s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1
    return 0
