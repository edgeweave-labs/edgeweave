"""Host 端的 BLE 橋（屬於平台，不進 SDK：它要用 Hub 的連線檔 cli.hubfile）：主機（BlueZ 中央）<-> ESP32 節點（GATT 周邊）<-> Hub（TCP）。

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
`bin/weave ble-bridge <藍牙位址>`（一台）；不給位址就為 Hub 裝置清單裡有藍牙位址的每一台連線
（link/ble_bridges.py：一個行程、每台裝置一條執行緒，每條執行緒各自一條 D-Bus 連線）。預設只做 RELIABLE（和 stream binding 一樣）。
"""
import os
import re
import select
import signal
import socket
import struct
import threading
import time

# BorrowLink GATT（PROTOCOL.md §6）。UUID 只有這一份，不要抄去別的地方。
SERVICE_UUID = "8767bac8-7f7d-4dfa-aae2-f24e1785091e"
CONTROL_UUID = "2558681a-40d2-4932-90bc-1dd18b5871ec"
RELIABLE_UUID = "b809c14e-36ed-4d47-8df7-6da79e181b19"
REALTIME_UUID = "c4f31099-2dfa-452a-8024-5f8f7c885e4f"

# stream binding 的 channel（docs/reference/stream-binding.md）<-> GATT characteristic。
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


# Host -> 節點 的寫入方式。PROTOCOL.md §6 規定 Control／Reliable Data 都用 Write With Response：節點用 ATT 回應
# 控制流量（它的接收佇列滿了就回 INSUFFICIENT_RESOURCES，橋等一下再送同一個 frame，不掉任何一個）。
# BlueZ 的 AcquireWrite（fd 式 IO）只支援 write-without-response：沒有回應就沒有流量控制，節點塞車時 frame 靜靜被丟，
# Reliable session 收到不連續 seq 就 RESET（2026-11-19 真機：OTA 兩次都死在第 4 塊）。所以預設用 WriteValue type=request。
# "command" 是舊的 fd 寫法，只留給比較的時候用。
WRITE_MODES = ("request", "command")
WRITE_RETRY_SECONDS = 5.0       # 節點一直回「忙」超過這麼久就當它壞了：丟出 BridgeError，常駐模式會重連
WRITE_RETRY_PAUSE = 0.02        # 忙的時候等一下再送（約一個連線間隔）
_WRITE_FATAL = ("NotConnected", "Not connected", "UnknownObject", "Does Not Exist", "NotAuthorized",
                "NotPermitted", "NotSupported", "Disconnected")


def write_with_retry(write_once, sleep=time.sleep, clock=time.monotonic, seconds=WRITE_RETRY_SECONDS,
                     pause=WRITE_RETRY_PAUSE):
    """把一個 frame 用 Write With Response 寫出去；節點回忙（任何非致命的錯）就等一下重送同一個 frame。

    write_once() 成功回傳、失敗丟例外（BlueZ 的 D-Bus 錯誤）。連線已經沒了之類的致命錯，或忙了 seconds 秒還不放，
    丟 BridgeError（呼叫端把它當 GATT 斷線）。回傳實際重送了幾次。"""
    deadline = clock() + seconds
    retries = 0
    while True:
        try:
            write_once()
            return retries
        except BridgeError:
            raise
        except Exception as e:  # noqa: BLE001 — dbus.DBusException 沒有共同的基底可以接，用訊息分辨
            text = "%s %s" % (type(e).__name__, e)
            if any(m in text for m in _WRITE_FATAL):
                raise BridgeError("GATT 寫入失敗（連線沒了）：%s" % e) from e
            if clock() >= deadline:
                raise BridgeError("節點 %.0f 秒都沒有接收我們的 frame（接收佇列一直是滿的）：%s" % (seconds, e)) from e
            retries += 1
            sleep(pause)


def norm_uuid(u):
    return str(u).lower()


def norm_addr(a):
    a = str(a).strip().upper()
    if not re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", a):
        raise ValueError("藍牙位址要是 AA:BB:CC:DD:EE:FF 的樣子：%r" % a)
    return a


class BridgeError(Exception):
    pass


class BridgeStopped(BridgeError):
    """有人要這座橋停下來（stop 事件）：不是錯誤，不重試；run() 的 finally 照常 Disconnect、關 Hub socket。"""


class NoAdvertError(BridgeError):
    """掃描期間沒收到這個裝置的廣播（睡著或停了）。常駐模式不逐次印，改由 AdvertWatch 只講狀態變化。"""


def _span(seconds):
    """秒 → 「45 秒」「12 分鐘」「3 小時 20 分」。"""
    s = int(seconds)
    if s < 120:
        return "%d 秒" % s
    m = s // 60
    if m < 120:
        return "%d 分鐘" % m
    return "%d 小時 %d 分" % (m // 60, m % 60)


class AdvertWatch:
    """廣播有沒有聽到：只在狀態變化時說話，不是每次重試都說。

    節點深睡或沒電時，橋每分鐘掃一次、每次都「沒收到」。逐次印會把 journald 洗掉，
    真正要查的那段時間（2026-11-20 觸控條斷電後的 01:50–03:40）反而被輪替掉。
    所以：第一次沒聽到印一行（帶起算的時刻）；之後每 summary_s 秒（預設 30 分鐘）印一行摘要；
    聽到了印一行（不見了多久、試了幾次）。聽到之後沒有「沒聽到」的記錄就不印。"""

    SUMMARY_S = 1800.0

    def __init__(self, addr, log=lambda m: print(m, flush=True), clock=time.monotonic, wall=time.time,
                 summary_s=SUMMARY_S):
        self.addr = addr
        self.log = log
        self.clock = clock
        self.wall = wall
        self.summary_s = summary_s
        self.since = None            # 開始聽不到的時刻（clock 與 wall 各一份）
        self.since_wall = None
        self.tries = 0
        self.last_said = None

    def _hhmm(self, t):
        return time.strftime("%H:%M", time.localtime(t))

    def missed(self, scan_seconds):
        now = self.clock()
        self.tries += 1
        if self.since is None:
            self.since, self.since_wall, self.last_said = now, self.wall(), now
            self.log("%d 秒內沒收到 %s 的廣播（%s 起）：板子在睡、沒電、或廣播停了（插 USB 的話送 bin/weave device wake 叫它一輪）。"
                     "之後每 %s 摘要一次，聽到了再說一聲，中間每分鐘的重試不印。" % (scan_seconds, self.addr, self._hhmm(self.since_wall),
                                                             _span(self.summary_s)))
        elif now - self.last_said >= self.summary_s:
            self.last_said = now
            self.log("還是沒收到 %s 的廣播：%s 起已經 %s、試了 %d 次。" % (self.addr, self._hhmm(self.since_wall), _span(now - self.since),
                                                                  self.tries))

    def heard(self):
        if self.since is None:
            return
        gone = self.clock() - self.since
        self.log("收到 %s 的廣播了：不見了 %s（%s–%s，試了 %d 次）。" % (self.addr, _span(gone), self._hhmm(self.since_wall),
                                                                 self._hhmm(self.wall()), self.tries))
        self.since = self.since_wall = self.last_said = None
        self.tries = 0


class Terminated(BaseException):
    """收到 SIGTERM／SIGINT：轉成例外讓 finally（Device1.Disconnect、關 Hub socket）跑完再離開。
    刻意繼承 BaseException：程式裡有好幾處 `except Exception` 在重試，不能被它們吞掉。"""

    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


def install_stop_handlers(sigmod=signal):
    """SIGTERM／SIGINT → 丟 Terminated。只攔第一次：之後的訊號恢復預設（清理卡住時再按一次 Ctrl-C 或 kill 能直接結束）。

    沒有這個，kill 掉 bridge 時 finally 不會跑，Device1.Disconnect 沒送出，BlueZ 那條 link 留著，
    板子以為 bridge 還在、HELLO 沒人讀（2026-11-19）。回傳舊的 handler，測試用來還原。"""
    stops = (sigmod.SIGTERM, sigmod.SIGINT)

    def handler(signum, _frame):
        for s_ in stops:
            sigmod.signal(s_, sigmod.SIG_DFL)
        raise Terminated(signum)

    return {s_: sigmod.signal(s_, handler) for s_ in stops}


class FatalBridgeError(BridgeError):
    """重試也沒用的錯（沒配對、bond 上換了 node_id）：常駐模式遇到也要停下來叫人。"""


def advertising_now(props):
    """BlueZ Device1 的屬性 → 這次掃描期間真的看到它了嗎（或已經連著）。

    已綁定的裝置永遠留在 BlueZ 的物件裡，「物件存在」不代表它在廣播；
    RSSI 只有在掃描期間收到廣播才會出現（停掃就清掉）。拿快取物件直接 Connect，
    板子沒在廣播時只會得到 le-connection-abort-by-local（2026-11-19 真機）。"""
    if bool(props.get("Connected", False)):
        return True
    return "RSSI" in props


class Relay:
    """GATT <-> Hub 的轉框狀態：Hub 的 TCP 用到才連，Hub 斷線不影響 GATT。

    深睡節點每輪結束都會關掉 session，Hub 那邊的 TCP 可能跟著斷；GATT link 還在，
    下一輪節點又從同一條 link 說 HELLO。所以 Hub 斷了只把 socket 丟掉，
    下一筆 GATT 來時再連（connect_hub 是可以換掉的工廠，測試用 socketpair）。"""

    # Hub 連不上時的退避（秒）：第一次失敗等 1 秒，之後加倍，最多 8 秒。
    # 退避期間進來的 GATT frame 直接丟掉（節點下一輪會重來），不去敲一個正在重啟的 Hub。
    HUB_BACKOFF_START = 1.0
    HUB_BACKOFF_MAX = 8.0

    def __init__(self, connect_hub, write_gatt, binding=None, log=print, clock=time.monotonic):
        self.connect_hub = connect_hub
        self.write_gatt = write_gatt          # (channel, frame) -> None
        self.binding = binding or BondBinding()
        self.log = log
        self.clock = clock
        self.sock = None
        self.buf = bytearray()
        self.retry_at = 0.0                   # 在這個時間點之前不重連 Hub
        self.backoff = self.HUB_BACKOFF_START
        self.dropped = 0                      # 連不上 Hub 期間丟掉的 frame 數

    def check_bond(self, frame):
        """只用在 GATT 進來的框（bonded peripheral 說的話）。"""
        op = frame_opcode(frame)
        if op is None:
            return
        ok, nid = self.binding.check(op, frame[3:])
        if not ok:
            raise FatalBridgeError("同一個 bond 上出現不同的 node_id（舊 %s，新 %s）：拒絕，可能是裝置被換掉了" % (
                self.binding.node_id, nid))

    def _connect(self):
        """連 Hub。連不上（Hub 重啟中）回 False：GATT 不動，退避後下一筆 frame 再試。"""
        now = self.clock()
        if now < self.retry_at:
            return False
        try:
            self.sock = self.connect_hub()
        except OSError as e:
            self.sock = None
            self.retry_at = now + self.backoff
            self.log("Hub 連不上（%s）；GATT 留著，%d 秒後再試，這一輪的 frame 丟掉（節點下一輪會重來）。" % (
                e.__class__.__name__, int(self.backoff)))
            self.backoff = min(self.HUB_BACKOFF_MAX, self.backoff * 2)
            return False
        self.buf = bytearray()
        self.retry_at = 0.0
        self.backoff = self.HUB_BACKOFF_START
        if self.dropped:
            self.log("Hub 回來了；斷線期間丟掉 %d 個 frame。" % self.dropped)
            self.dropped = 0
        return True

    def from_gatt(self, uuid, value):
        """回 True＝已送進 Hub；False＝Hub 連不上，這個 frame 丟掉了。"""
        self.check_bond(value)
        if self.sock is not None and uuid.lower() == CONTROL_UUID and frame_opcode(value) == OP_HELLO:
            # 節點每說一次 HELLO 就是一個新的 session（BorrowLink 一條 link 一次一個 session），Hub 那頭也要是一條新的連線。
            # 舊連線留著的話，新的 HELLO 會落在 Hub 上一個還沒結束的 session 裡（節點放棄上一輪時沒有關它），
            # Hub 回 RESET，舊 session 的殘餘 frame 又會寫進下一輪（2026-11-19 真機：節點每 130 ms 開一次 session、
            # 每次都被打斷，九千多輪）。
            self.drop_hub()
            self.log("節點開了新的 session（HELLO）：換一條新的 Hub 連線。")
        if self.sock is None:
            if not self._connect():
                self.dropped += 1
                return False
            self.log("兩邊都通了（GATT＋Hub），開始轉框。")
        try:
            self.sock.sendall(gatt_to_stream(uuid, value))
        except OSError:
            # Hub 剛好在這時關了這輪的連線（RST／broken pipe）：重連一次再送，GATT 不受影響
            self.drop_hub()
            if not self._connect():
                self.dropped += 1
                return False
            self.log("Hub 連線剛斷，重連後再送。")
            try:
                self.sock.sendall(gatt_to_stream(uuid, value))
            except OSError:
                self.drop_hub()
                self.dropped += 1
                return False
        return True

    def from_hub(self):
        """Hub socket 可讀時呼叫。回 False＝Hub 斷了（socket 已關，GATT 照舊）。"""
        try:
            data = self.sock.recv(65536)
        except OSError:
            data = b""   # RST（對方關線時還有沒讀的資料）和正常關線一樣處理
        if not data:
            self.drop_hub()
            self.log("Hub 這輪的連線關了；GATT 留著，等節點下一輪再連。")
            return False
        self.buf += data
        frames, rest = split_stream(self.buf)
        self.buf = bytearray(rest)
        for channel, frame in frames:
            # 不檢查 Hub 送出的框：那裡的 HELLO／ACCEPT 帶的是 Hub 自己的 node_id，
            # bond 綁的是藍牙那頭的裝置（PROTOCOL.md §5；2026-11-19 真機：ACCEPT 被誤判成換了裝置）
            self.write_gatt(channel, frame)
        return True

    def drop_hub(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.buf = bytearray()


SERVICE_UUID_L = SERVICE_UUID.lower()


def _need_dbus():
    try:
        import dbus
        return dbus
    except ImportError as e:
        raise BridgeError("缺 dbus-python（/usr/bin/python3 要能 import dbus）：它是系統套件，這台應該本來就有") from e


class Bridge:
    """BlueZ 中央＋Hub TCP 之間的位元組橋。跑起來就不停，直到其中一邊斷線。

    一定要是已經配對過的裝置（先用 bluetoothctl pair 好；見 docs/reference/ble-bridge.md）。
    """

    def __init__(self, addr, hub_host, hub_port, scan_seconds=30, connect_timeout=30, write_mode="request", name=None, stop=None, bus_factory=None):
        """name：裝置的名字，每行 log 前面加 [name]（好幾台一起跑時分得出是誰）。stop：threading.Event，設了就盡快停（見 BridgeStopped）。
        bus_factory：給這座橋一條 D-Bus 連線；預設是自己的私有連線（dbus.SystemBus(private=True)）：BlueZ 的掃描是每個 D-Bus 連線各算一份，
        一座橋停掃不會停掉別座橋的掃描（好幾台一起跑的前提）。"""
        if write_mode not in WRITE_MODES:
            raise ValueError("write_mode 要是 %s 其中之一：%r" % ("／".join(WRITE_MODES), write_mode))
        self.write_mode = write_mode
        self.name = name
        self.stop_event = stop if stop is not None else threading.Event()
        self._bus_factory = bus_factory
        self.addr = norm_addr(addr)
        self.hub_host = hub_host
        self.hub_port = hub_port
        self.scan_seconds = scan_seconds
        self.connect_timeout = connect_timeout
        self.binding = BondBinding()
        self._bus = None
        self._notify_fds = {}      # uuid -> os fd
        self._write_fds = {}       # uuid -> (os fd 或 None（request 模式沒有 fd）, mtu)
        self._char_paths = {}      # uuid -> BlueZ characteristic 物件路徑（WriteValue 用）
        self._relay = None
        self._dobj = None
        self.linked_once = False
        self.advert = AdvertWatch(self.addr, log=self._say)

    def _say(self, msg):
        """每一行 log 的唯一出口：有名字就加 [name] 前綴（print 在呼叫時才查，測試可以換掉它）。"""
        print(("[%s] %s" % (self.name, msg)) if self.name else msg, flush=True)

    def _nap(self, seconds):
        """睡一下，但被 stop 叫醒就停（BridgeStopped）。"""
        if self.stop_event.wait(seconds):
            raise BridgeStopped("被要求停止")

    def _check_stop(self):
        if self.stop_event.is_set():
            raise BridgeStopped("被要求停止")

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
                return path, dict(ifs["org.bluez.Device1"])
        return None, None

    def _wait_advertising(self, deadline):
        """掃描期間等到真的收到它的廣播（見 advertising_now）；物件存在不算。"""
        while time.monotonic() < deadline:
            path, props = self._find_device()
            if path is not None and advertising_now(props):
                self.advert.heard()
                return path
            self._nap(0.5)
        self.advert.missed(self.scan_seconds)
        raise NoAdvertError("%d 秒內沒收到 %s 的廣播" % (self.scan_seconds, self.addr))

    def _wait_prop(self, path, iface, name, want=True, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if bool(self._prop(path, iface, name)) == want:
                    return
            except Exception:  # noqa: BLE001 — 物件還沒出現就繼續等
                pass
            self._nap(0.5)
        raise BridgeError("%s 的 %s 等不到 %r（%d 秒超時）" % (path, name, want, timeout))

    def _acquire(self, char_path, how):
        dbus = _need_dbus()
        obj = self._bus.get_object("org.bluez", char_path)
        fn = obj.get_dbus_method("AcquireNotify" if how == "notify" else "AcquireWrite",
                                 "org.bluez.GattCharacteristic1")
        fd, mtu = fn(dbus.Dictionary({}, signature="sv"))
        return fd.take(), int(mtu)

    def _connect(self, dev):
        """連到 ServicesResolved；BlueZ 偶爾 abort（對方剛好換頻道、背景自動連線搶先），期限內重試。"""
        dobj = self._bus.get_object("org.bluez", dev)
        self._dobj = dobj       # 一開始 Connect 就要記下來：中途被 kill 或失敗時 _close 才知道要 Disconnect
        deadline = time.monotonic() + self.connect_timeout
        last = None
        while time.monotonic() < deadline:
            try:
                if not bool(self._prop(dev, "org.bluez.Device1", "Connected")):
                    dobj.Connect(dbus_interface="org.bluez.Device1")
                self._wait_prop(dev, "org.bluez.Device1", "ServicesResolved", True,
                                max(1, int(deadline - time.monotonic())))
                return dobj
            except BridgeError:
                raise
            except Exception as e:  # noqa: BLE001
                last = e
                self._nap(1.0)
        raise BridgeError(
            "連線失敗：%s。反覆失敗多半是板子那邊沒有 bond（例如 bond 沒存進 NVS、或板子被重燒過）："
            "bluetoothctl remove %s 後重新 pair＋trust（見 docs/reference/ble-bridge.md）" % (last, self.addr))

    # ---- 主流程

    def run(self):
        """接上一次：等廣播 → 連線 → 轉框，直到 GATT 斷線。Hub 那邊斷線不算結束（見 Relay）。"""
        dbus = _need_dbus()
        if self._bus is None:
            self._bus = self._bus_factory() if self._bus_factory is not None else dbus.SystemBus(private=True)
        try:
            self._run_on_bus(dbus)
        finally:
            self._close()      # 不管是 GATT 斷線、錯誤、被要求停還是 SIGTERM：Disconnect＋關 Hub socket 一定要做到

    def _run_on_bus(self, dbus):
        adapter = self._adapter()
        ad = self._bus.get_object("org.bluez", adapter)
        ad.SetDiscoveryFilter(dbus.Dictionary({"Transport": "le", "UUIDs": [SERVICE_UUID_L]},
                                              signature="sv"),
                              dbus_interface="org.bluez.Adapter1")
        try:
            ad.StartDiscovery(dbus_interface="org.bluez.Adapter1")
        except Exception as e:  # noqa: BLE001 — 已經在掃描也沒關係
            msg = str(e).lower()
            if not any(k in msg for k in ("inprogress", "in progress", "already")):
                raise BridgeError("開始掃描失敗：%s" % e) from e
        try:
            dev = self._wait_advertising(time.monotonic() + self.scan_seconds)
        finally:
            try:
                ad.StopDiscovery(dbus_interface="org.bluez.Adapter1")
            except Exception:  # noqa: BLE001
                pass
        paired = bool(self._prop(dev, "org.bluez.Device1", "Paired"))
        if not paired:
            raise FatalBridgeError(
                "還沒和 %s 配對（bonded＋encrypted 是連線前提）。先配對：\n"
                "  bluetoothctl → scan on → pair %s → trust %s → quit\n"
                "配好再跑一次。" % (self.addr, self.addr, self.addr))
        self._session(dev)

    def _session(self, dev):
        """連上 → 取 characteristic → 轉框，直到 GATT 斷線。清理由呼叫者（run）的 finally 負責。"""
        self._connect(dev)

        chars = {}
        for path, ifs in self._objects().items():
            if "org.bluez.GattCharacteristic1" not in ifs:
                continue
            if not path.startswith(dev + "/"):
                continue
            uuid = str(ifs["org.bluez.GattCharacteristic1"].get("UUID", "")).lower()
            if uuid in UUID_CHANNEL:
                chars[uuid] = path
        for need in (CONTROL_UUID.lower(), RELIABLE_UUID.lower()):
            if need not in chars:
                raise FatalBridgeError("裝置上找不到 BorrowLink characteristic %s：它是 BorrowLink 節點嗎？" % need)
        self._char_paths = dict(chars)
        notify_mtu = {}
        for uuid in (CONTROL_UUID.lower(), RELIABLE_UUID.lower()):
            fd, m = self._acquire(chars[uuid], "notify")
            self._notify_fds[uuid] = fd
            notify_mtu[uuid] = m
        for uuid in (CONTROL_UUID.lower(), RELIABLE_UUID.lower()):
            if self.write_mode == "command":
                fd, mtu = self._acquire(chars[uuid], "write")
            else:
                # request 模式不能 AcquireWrite（BlueZ 會鎖死 WriteValue）；MTU 取 AcquireNotify 回來的那個（同一條連線）
                fd, mtu = None, notify_mtu[uuid]
            self._write_fds[uuid] = (fd, mtu)
        cw, rw = self._write_fds[CONTROL_UUID.lower()][1], self._write_fds[RELIABLE_UUID.lower()][1]
        self._say("已接上 %s（GATT MTU：control %d、reliable %d；寫入方式 %s）。Hub %s:%d 等第一筆框再連。" % (
            self.addr, cw, rw, self.write_mode, self.hub_host, self.hub_port))

        relay = Relay(lambda: socket.create_connection((self.hub_host, self.hub_port), timeout=15),
                      self._send_gatt, binding=self.binding, log=self._say)
        self._relay = relay
        self.linked_once = True
        while True:
            rlist = list(self._notify_fds.values())
            if relay.sock is not None:
                rlist.append(relay.sock)
            r, _, _ = select.select(rlist, [], [], 1.0)       # 一秒醒一次，看有沒有人要它停
            self._check_stop()
            for f in r:
                if f is relay.sock:
                    relay.from_hub()
                else:
                    uuid = next(u for u, fd in self._notify_fds.items() if fd == f)
                    try:
                        value = os.read(f, 4096)
                    except OSError as e:
                        raise BridgeError("GATT 斷線了（%s）" % e) from e
                    if not value:
                        raise BridgeError("GATT 斷線了（裝置走遠或睡著了）")
                    relay.from_gatt(uuid, value)

    def device_connected(self):
        """BlueZ 那邊這個裝置現在是不是 Connected（背景自動重連會讓它在 bridge 還沒動作前就連上）。"""
        try:
            _path, props = self._find_device()
        except Exception:  # noqa: BLE001 — 查不到就當沒連，照原本的退避
            return False
        return bool(props) and bool(props.get("Connected", False))

    def run_forever(self, sleep=None, max_backoff=30.0):
        """常駐：斷了就回頭等廣播再連。重試也沒用的錯（FatalBridgeError）才停。

        GATT 斷線後如果 BlueZ 已經把裝置重新連上（trusted 裝置會背景自動重連，板子那邊 CCCD 也已還原），
        不要再等退避——退避期間板子的 HELLO 沒人讀，開機第一輪 session 就是這樣開不起來（2026-11-19）。
        只放行「剛剛真的接上過」或「上一次沒跳過」的情況，避免連得上卻總是接不起來時空轉。
        stop 事件一設就回來（BridgeStopped 不算錯誤，直接結束）；sleep 預設是會被 stop 叫醒的睡法（測試可以換掉）。"""
        sleep = sleep or self._nap
        backoff = 2.0
        skipped_last = False
        while True:
            self.linked_once = False
            try:
                self.run()
            except (FatalBridgeError, BridgeStopped):
                raise
            except NoAdvertError:
                pass                       # AdvertWatch 已經照狀態變化說過話了；這裡不逐次印
            except BridgeError as e:
                if self.device_connected() and (self.linked_once or not skipped_last):
                    self._say("這次斷了：%s；BlueZ 那邊裝置已經連著，馬上接。" % e)
                    skipped_last = True
                    backoff = 2.0
                    continue
                self._say("這次斷了：%s；%d 秒後重新等廣播。" % (e, int(backoff)))
            skipped_last = False
            if self.linked_once:
                backoff = 2.0
            sleep(backoff)
            if not self.linked_once:
                backoff = min(max_backoff, backoff * 2)

    def _send_gatt(self, channel, frame):
        try:
            uuid = CHANNEL_UUID[channel]
        except KeyError:
            raise BridgeError("stream 那邊來了不認得的 channel %r" % (channel,)) from None
        wfd, mtu = self._write_fds[uuid]
        ok, limit = check_fit(mtu, len(frame))
        if not ok:
            raise BridgeError("frame %d bytes 超過 GATT 上限 %d（MTU %d）：session 層沒照 max_rx 切" % (len(frame), limit, mtu))
        if wfd is None:
            write_with_retry(lambda: self._write_value(uuid, frame))
        else:
            os.write(wfd, frame)

    def _write_value(self, uuid, frame):
        """GattCharacteristic1.WriteValue（type=request）：節點的 ATT 回應回來才返回；節點忙就丟 D-Bus 錯誤。"""
        dbus = _need_dbus()
        obj = self._bus.get_object("org.bluez", self._char_paths[uuid])
        obj.WriteValue(dbus.Array([dbus.Byte(b) for b in frame], signature="y"),
                       dbus.Dictionary({"type": "request"}, signature="sv"),
                       dbus_interface="org.bluez.GattCharacteristic1")

    def _close(self):
        for fd in list(self._notify_fds.values()) + [w for w, _ in self._write_fds.values() if w is not None]:
            try:
                os.close(fd)
            except OSError:
                pass
        self._notify_fds, self._write_fds = {}, {}
        if self._relay is not None:
            self._relay.drop_hub()     # GATT 沒了：Hub 那邊也要知道節點離線
            self._relay = None
        if self._dobj is not None:
            try:
                self._dobj.Disconnect(dbus_interface="org.bluez.Device1")
            except Exception:  # noqa: BLE001
                pass
            self._dobj = None

    def shutdown(self):
        """這座橋用完了：關掉它私有的 D-Bus 連線（BlueZ 才會放掉這座橋開的掃描）。run() 之間不關，斷線後 device_connected() 還要用它。"""
        self._close()
        if self._bus is not None:
            try:
                self._bus.close()
            except Exception:  # noqa: BLE001
                pass
            self._bus = None


def hub_target(info, hub_addr=None):
    """bridge 要接 Hub 的哪個位址：實體節點一定做 HMAC 認證，只有區網監聽收；
    127.0.0.1 的 token 監聽會讓節點卡在 auth: hello not accepted（2026-11-19 真機）。
    hub_addr（HOST:PORT）優先，其次連線檔的 lan_host／lan_port；都沒有就丟 ValueError 講清楚。"""
    if hub_addr:
        host, sep, port = str(hub_addr).rpartition(":")
        if not sep or not host or not port.isdigit():
            raise ValueError("--hub-addr 要是 HOST:PORT：%r" % hub_addr)
        return host, int(port)
    if info.get("lan_host") and info.get("lan_port"):
        return info["lan_host"], int(info["lan_port"])
    raise ValueError("Hub 連線檔裡沒有區網監聽（lan_host／lan_port）：實體節點要 HMAC 認證，token 監聽不收。"
                     "Hub 要用 --listen-lan 起；舊的 Hub 用 --hub-addr HOST:PORT 指定")


def run_bridge(bridge, forever, install=install_stop_handlers):
    """跑 bridge 到結束；收到 SIGTERM／SIGINT 時讓 bridge 的 finally 清完（Disconnect、關 Hub）再回傳 128+訊號。"""
    old = install()
    try:
        bridge.run_forever() if forever else bridge.run()
    except Terminated as t:
        print("收到訊號 %d：已斷開 BLE 連線並關閉 Hub 連線，結束。" % t.signum, flush=True)
        return 128 + t.signum
    finally:
        getattr(bridge, "shutdown", lambda: None)()
        for sig_, h in (old or {}).items():
            try:
                signal.signal(sig_, h)
            except (ValueError, OSError, TypeError):
                pass
    return 0


def main(argv=None):
    """bin/weave ble-bridge 的進入點（只做參數與錯誤訊息，邏輯全在上面，測試不碰這裡）。"""
    import argparse
    import sys
    import traceback
    p = argparse.ArgumentParser(prog="weave ble-bridge",
                                description="Host 端的 BLE 橋：把 BorrowLink GATT 節點接到 Hub（只轉框，不跑 session）。")
    p.add_argument("device", nargs="?", default=None,
                   help="裝置的藍牙位址（AA:BB:CC:DD:EE:FF；要先配對好）。不給＝為 Hub 裝置清單裡有藍牙位址的每一台連線（weave device ble 登記；一直跑）")
    p.add_argument("--hub-file", default=None, help="Hub 連線檔（預設和 sim 一樣）")
    p.add_argument("--scan-seconds", type=int, default=30, help="等廣播出現最多幾秒")
    p.add_argument("--forever", action="store_true", help="常駐：斷線就回頭等廣播再連（Hub 每輪斷線不影響 GATT）")
    p.add_argument("--hub-addr", default=None, metavar="HOST:PORT", help="Hub 的區網 HMAC 監聽（預設讀連線檔的 lan_host／lan_port）")
    p.add_argument("--write-mode", choices=WRITE_MODES, default="request",
                   help="Host→節點的寫入方式：request（預設，Write With Response，節點塞車時重送，不掉 frame）；"
                        "command（舊的 fd 式 write-without-response，沒有流量控制）")
    a = p.parse_args(argv)
    if a.device is None:
        from link import ble_bridges
        try:
            return ble_bridges.serve(a.hub_file, a.hub_addr, a.scan_seconds, a.write_mode)
        except KeyboardInterrupt:
            return 130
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
        try:
            host, port = hub_target(info, a.hub_addr)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        b = Bridge(addr, host, port, scan_seconds=a.scan_seconds, write_mode=a.write_mode)
        rc = run_bridge(b, a.forever)
        if rc:
            return rc
    except BridgeError as e:
        print("停了：%s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1
    return 0
