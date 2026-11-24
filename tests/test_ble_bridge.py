"""ble-bridge 的轉框邏輯測試：不碰 radio、不碰 D-Bus、不碰 Hub，全是純函式。

真機對接（掃描→配對→連線→轉框）要手動驗，見 docs/reference/ble-bridge.md。
"""
import struct
import unittest

from link import ble_bridge as bb


def frame(seq, opcode, payload=b""):
    return struct.pack(">H", seq) + bytes([opcode]) + bytes(payload)


class SplitStream(unittest.TestCase):
    def test_one_complete_frame(self):
        f = frame(7, 0x00, b"hello")
        wire = bytes([1]) + struct.pack(">H", len(f)) + f
        frames, rest = bb.split_stream(wire)
        self.assertEqual(frames, [(1, f)])
        self.assertEqual(rest, b"")

    def test_fragmented_arrival(self):
        f = frame(7, 0x00, b"hello")
        wire = bytes([1]) + struct.pack(">H", len(f)) + f
        frames, rest = bb.split_stream(wire[:5])
        self.assertEqual(frames, [])
        self.assertEqual(rest, wire[:5])
        frames, rest = bb.split_stream(wire[:5] + wire[5:])
        self.assertEqual(frames, [(1, f)])
        self.assertEqual(rest, b"")

    def test_two_frames_and_trailing_fragment(self):
        f1 = frame(0, 0x10, b"A" * 15)
        f2 = frame(1, 0x00, b"B")
        wire = bytes([0]) + struct.pack(">H", len(f1)) + f1 + bytes([2]) + struct.pack(">H", len(f2)) + f2
        frames, rest = bb.split_stream(wire + b"\x01\x00")
        self.assertEqual(frames, [(0, f1), (2, f2)])
        self.assertEqual(rest, b"\x01\x00")

    def test_empty(self):
        self.assertEqual(bb.split_stream(b""), ([], b""))


class GattMapping(unittest.TestCase):
    def test_channel_selects_characteristic(self):
        f = frame(3, 0x01, b"xy")
        uuid, value = bb.stream_to_gatt(1, f)
        self.assertEqual(uuid, bb.RELIABLE_UUID)
        self.assertEqual(value, f)
        uuid, value = bb.stream_to_gatt(0, f)
        self.assertEqual(uuid, bb.CONTROL_UUID)

    def test_unknown_channel_refused(self):
        with self.assertRaises(KeyError):
            bb.CHANNEL_UUID[9]

    def test_round_trip(self):
        for ch in (0, 1, 2):
            f = frame(300, 0x00, b"payload-%d" % ch)
            uuid, value = bb.stream_to_gatt(ch, f)
            wire = bb.gatt_to_stream(uuid, value)
            frames, rest = bb.split_stream(wire)
            self.assertEqual((frames, rest), ([(ch, f)], b""))


class HelloParsing(unittest.TestCase):
    def test_hello_node_id(self):
        payload = b"\x01\x04\x00\x12\x34" + struct.pack(">Q", 0xAABBCC) + struct.pack(">H", 500)
        self.assertEqual(bb.parse_node_id(0x10, payload), 0xAABBCC)

    def test_accept_node_id(self):
        payload = b"\x01\x00\x12\x34" + struct.pack(">Q", 0x112233) + struct.pack(">H", 20)
        self.assertEqual(bb.parse_node_id(0x11, payload), 0x112233)

    def test_other_opcodes_ignored(self):
        self.assertIsNone(bb.parse_node_id(0x00, b"hello"))
        self.assertIsNone(bb.parse_node_id(0x13, b"\x10"))
        self.assertIsNone(bb.parse_node_id(0x10, b"short"))

    def test_frame_opcode(self):
        self.assertEqual(bb.frame_opcode(frame(0, 0x12)), 0x12)
        self.assertIsNone(bb.frame_opcode(b"\x00\x01"))


class FitCheck(unittest.TestCase):
    def test_exact_fit_passes(self):
        ok, limit = bb.check_fit(23, 20)      # 預設 ATT_MTU 23：value 上限 20
        self.assertTrue(ok)
        self.assertEqual(limit, 20)

    def test_one_byte_over_fails(self):
        ok, limit = bb.check_fit(23, 21)
        self.assertFalse(ok)

    def test_big_mtu(self):
        ok, _ = bb.check_fit(512, 509 + 1)
        self.assertFalse(ok)
        ok, limit = bb.check_fit(512, 509)
        self.assertTrue(ok)
        self.assertEqual(limit, 509)


class BondBinding(unittest.TestCase):
    def test_first_hello_pins_the_node(self):
        b = bb.BondBinding()
        hello = b"\x01\x04\x00\x12\x34" + struct.pack(">Q", 7) + struct.pack(">H", 20)
        ok, nid = b.check(0x10, hello)
        self.assertTrue(ok)
        self.assertEqual(nid, 7)

    def test_same_node_again_ok(self):
        b = bb.BondBinding()
        hello = b"\x01\x04\x00\x12\x34" + struct.pack(">Q", 7) + struct.pack(">H", 20)
        b.check(0x10, hello)
        ok, _ = b.check(0x10, hello)
        self.assertTrue(ok)

    def test_different_node_refused(self):
        b = bb.BondBinding()
        b.check(0x10, b"\x01\x04\x00\x12\x34" + struct.pack(">Q", 7) + struct.pack(">H", 20))
        ok, nid = b.check(0x11, b"\x01\x00\x12\x34" + struct.pack(">Q", 8) + struct.pack(">H", 20))
        self.assertFalse(ok)
        self.assertEqual(nid, 8)

    def test_non_handshake_ignored(self):
        b = bb.BondBinding()
        ok, nid = b.check(0x00, b"data-bytes")
        self.assertTrue(ok)
        self.assertIsNone(nid)

    def test_zero_node_id_ignored(self):
        b = bb.BondBinding()
        ok, nid = b.check(0x10, b"\x01\x04\x00\x12\x34" + struct.pack(">Q", 0) + struct.pack(">H", 20))
        self.assertTrue(ok)
        self.assertIsNone(nid)
        self.assertIsNone(b.node_id)


class NormAddr(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(bb.norm_addr("02:00:5e:00:01:05"), "02:00:5E:00:01:05")

    def test_bad(self):
        with self.assertRaises(ValueError):
            bb.norm_addr("not-a-mac")


if __name__ == "__main__":
    unittest.main()
