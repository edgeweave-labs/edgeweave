"""韌體 GATT UUID 必須和 BorrowLink 契約一致：小端序手寫很容易抄錯一個 byte
（2026-11-19 真機：Reliable Data 錯三個 byte，bridge 連上卻找不到 characteristic）。
這裡把 lcd_ble 的 BLE_UUID128_INIT 位元組還原成字串，和
deps/borrowlink/docs/PROTOCOL.md §6 的表格逐項比對，錯了建置期就抓出來。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOARD_BLE = ROOT / "firmware" / "idf" / "lcd349" / "components" / "lcd_ble" / "board_ble.cpp"
PROTOCOL = ROOT / "deps" / "borrowlink" / "docs" / "PROTOCOL.md"


def init_to_uuid(byte_list):
    """BLE_UUID128_INIT 的 16 個小端序位元組 → canonical 大寫字串。"""
    rev = list(reversed(byte_list))
    h = "".join("%02X" % b for b in rev)
    return "%s-%s-%s-%s-%s" % (h[0:8], h[8:12], h[12:16], h[16:20], h[20:32])


def read_fw_uuids():
    src = BOARD_BLE.read_text()
    out = {}
    for name in ("kSvcUuid", "kCtrlUuid", "kRelUuid"):
        m = re.search(name + r"\s*=\s*BLE_UUID128_INIT\(([^)]*)\)", src)
        assert m, name
        out[name] = init_to_uuid([int(x.strip(), 16) for x in m.group(1).split(",")])
    return out


def read_protocol_uuids():
    out = {}
    for line in PROTOCOL.read_text().splitlines():
        m = re.match(r"\|\s*(BorrowLink Service|Control|Reliable Data)\s*\|\s*([0-9A-Fa-f-]{36})\s*\|", line)
        if m:
            out[m.group(1)] = m.group(2).upper()
    return out


class BleUuidTests(unittest.TestCase):
    def test_fw_matches_protocol(self):
        fw = read_fw_uuids()
        proto = read_protocol_uuids()
        self.assertEqual(proto["BorrowLink Service"], fw["kSvcUuid"], "service 對不上 PROTOCOL.md")
        self.assertEqual(proto["Control"], fw["kCtrlUuid"], "control 對不上 PROTOCOL.md")
        self.assertEqual(proto["Reliable Data"], fw["kRelUuid"], "reliable 對不上 PROTOCOL.md")


if __name__ == "__main__":
    unittest.main()
