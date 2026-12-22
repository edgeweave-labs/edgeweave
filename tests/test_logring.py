"""sys.log 的環形緩衝：C 版（Molt 的 deps/molt/src/logring.c，編成 build/libmolt_logring.so；Molt 自己的主機測試在它的 repo）的行為，
以及它和 Python 版（hostnode/logring.py）在隨機輸入下逐一相同。純函式：沒有網路、沒有 Hub。"""
import ctypes
import random
import unittest

from hostnode.logring import LogRing
from tests.support import build

MAX_LINE = 200


class CRing(ctypes.Structure):
    _fields_ = [("buf", ctypes.c_void_p), ("cap", ctypes.c_uint32), ("head", ctypes.c_uint32), ("used", ctypes.c_uint32),
                ("partial", ctypes.c_uint32), ("lines", ctypes.c_uint32), ("first_seq", ctypes.c_uint32),
                ("next_seq", ctypes.c_uint32), ("epoch", ctypes.c_uint32), ("esc", ctypes.c_uint8),
                ("skipping", ctypes.c_uint8), ("lock", ctypes.c_void_p), ("unlock", ctypes.c_void_p),
                ("lock_ctx", ctypes.c_void_p), ("persist", ctypes.c_void_p)]


class CLine(ctypes.Structure):
    _fields_ = [("seq", ctypes.c_uint32), ("off", ctypes.c_uint16), ("len", ctypes.c_uint16)]


class CRead(ctypes.Structure):
    _fields_ = [("count", ctypes.c_uint32), ("epoch", ctypes.c_uint32), ("next", ctypes.c_uint32), ("dropped", ctypes.c_uint32),
                ("more", ctypes.c_int), ("reset", ctypes.c_int)]


LOCKFN = ctypes.CFUNCTYPE(None, ctypes.c_void_p)


class CLog:
    def __init__(self, cap=1024, epoch=0x1234):
        self.lib = ctypes.CDLL(str(build("build/libmolt_logring.so")))
        self.lib.molt_logring_init.argtypes = [ctypes.POINTER(CRing), ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32]
        self.lib.molt_logring_write.argtypes = [ctypes.POINTER(CRing), ctypes.c_char_p, ctypes.c_size_t]
        self.lib.molt_logring_set_lock.argtypes = [ctypes.POINTER(CRing), LOCKFN, LOCKFN, ctypes.c_void_p]
        self.lib.molt_logring_read.argtypes = [ctypes.POINTER(CRing), ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                               ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(CLine), ctypes.c_uint32,
                                               ctypes.POINTER(CRead)]
        self.buf = ctypes.create_string_buffer(cap)
        self.r = CRing()
        self.rc = self.lib.molt_logring_init(ctypes.byref(self.r), self.buf, cap, epoch)
        self.locks = 0

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        self.lib.molt_logring_write(ctypes.byref(self.r), data, len(data))

    def read(self, after=-1, max_lines=40, text_cap=2400, out_cap=40, epoch=0):
        text = ctypes.create_string_buffer(text_cap)
        out = (CLine * out_cap)()
        res = CRead()
        self.lib.molt_logring_read(ctypes.byref(self.r), 1 if after >= 0 else 0, max(after, 0), epoch, max_lines, text, text_cap,
                                   out, out_cap, ctypes.byref(res))
        lines = [(out[i].seq, text.raw[out[i].off:out[i].off + out[i].len].decode("ascii")) for i in range(res.count)]
        return {"lines": lines, "epoch": res.epoch, "next": res.next, "dropped": res.dropped, "more": bool(res.more), "reset": bool(res.reset)}


class RingBasics(unittest.TestCase):
    def test_too_small_is_refused(self):
        self.assertEqual(CLog(cap=100).rc, -1)

    def test_lines_get_increasing_sequence_numbers(self):
        r = CLog()
        r.write("one\ntwo\nthree\n")
        got = r.read()
        self.assertEqual(got["lines"], [(1, "one"), (2, "two"), (3, "three")])
        self.assertEqual(got["next"], 3)
        self.assertFalse(got["more"] or got["reset"])
        self.assertEqual(got["dropped"], 0)

    def test_partial_line_is_invisible_until_newline(self):
        r = CLog()
        r.write("hel")
        self.assertEqual(r.read()["lines"], [])
        r.write("lo\n")
        self.assertEqual(r.read()["lines"], [(1, "hello")])

    def test_tail_returns_last_n_and_after_returns_newer_only(self):
        r = CLog()
        for i in range(1, 11):
            r.write("l%d\n" % i)
        self.assertEqual([s for s, _ in r.read(after=-1, max_lines=3)["lines"]], [8, 9, 10])
        got = r.read(after=7)
        self.assertEqual([s for s, _ in got["lines"]], [8, 9, 10])
        self.assertEqual(got["next"], 10)
        again = r.read(after=10)                       # 沒有新行：next 不動，不重複
        self.assertEqual((again["lines"], again["next"], again["dropped"]), ([], 10, 0))

    def test_max_lines_limits_and_sets_more(self):
        r = CLog()
        for i in range(1, 11):
            r.write("l%d\n" % i)
        got = r.read(after=0, max_lines=4)
        self.assertEqual([s for s, _ in got["lines"]], [1, 2, 3, 4])
        self.assertTrue(got["more"])
        self.assertEqual(got["next"], 4)

    def test_text_budget_limits_and_sets_more(self):
        r = CLog(cap=4096)
        for i in range(30):
            r.write(("x" * 99) + "\n")
        got = r.read(after=0, text_cap=350)
        self.assertEqual(len(got["lines"]), 3)          # 每行 99+1 位元組
        self.assertTrue(got["more"])

    def test_overflow_drops_oldest_whole_lines_and_counts_dropped(self):
        r = CLog(cap=1024)
        for i in range(1, 101):
            r.write("line %03d xxxxxxxxxxxxxxxxxxxx\n" % i)    # 每行 29 位元組
        got = r.read(after=0, max_lines=40, text_cap=4096, out_cap=40)
        first = got["lines"][0][0]
        self.assertGreater(first, 1)
        self.assertEqual(got["dropped"], first - 1)         # 想從第 1 行讀，前面被擠掉的行數
        for s, t in got["lines"]:
            self.assertEqual(t, "line %03d xxxxxxxxxxxxxxxxxxxx" % s)   # 留下來的都是整行，沒有被切半
        self.assertEqual(r.read(after=-1, max_lines=1)["lines"][0][0], 100)   # 最新的永遠在

    def test_sequence_numbers_are_never_reused_after_overflow(self):
        r = CLog(cap=1024)
        for i in range(500):
            r.write("n%d\n" % i)
        self.assertEqual(r.read(after=-1, max_lines=1)["lines"], [(500, "n499")])

    def test_after_beyond_latest_means_reboot_reset(self):
        r = CLog()
        r.write("a\nb\n")
        got = r.read(after=99)
        self.assertTrue(got["reset"])
        self.assertEqual([s for s, _ in got["lines"]], [1, 2])

    def test_epoch_mismatch_means_reboot_even_when_the_sequence_looks_fine(self):
        r = CLog(epoch=0xAAAA)
        r.write("a\nb\nc\n")
        ok = r.read(after=1, epoch=0xAAAA)
        self.assertFalse(ok["reset"])
        self.assertEqual([s for s, _ in ok["lines"]], [2, 3])
        rebooted = r.read(after=1, epoch=0xBBBB)           # 新開機的緩衝剛好也有 3 行：只靠序號看不出來
        self.assertTrue(rebooted["reset"])
        self.assertEqual([s for s, _ in rebooted["lines"]], [1, 2, 3])
        self.assertEqual(r.read(after=1, epoch=0)["reset"], False)   # 0＝第一次問，不檢查
        self.assertEqual(ok["epoch"], 0xAAAA)

    def test_ansi_colors_cr_and_controls_are_stripped(self):
        r = CLog()
        r.write("\x1b[0;32mI (123) edgeweave: hello\x1b[0m\r\n")
        r.write("a\x07b\x00c\td\n")
        self.assertEqual([t for _, t in r.read()["lines"]], ["I (123) edgeweave: hello", "abc\td"])

    def test_a_control_sequence_that_was_cut_off_does_not_eat_the_end_of_its_line(self):
        for r in (CLog(), LogRing()):
            r.write("one\x1b\ntwo\x1b[0;3\nmore\n")
            self.assertEqual(r.read(0, 40, 4096)["lines"], [(1, "one"), (2, "two"), (3, "more")])

    def test_non_ascii_becomes_question_mark_so_text_is_valid(self):
        r = CLog()
        r.write("中a\n")
        t = r.read()["lines"][0][1]
        self.assertEqual(t, "???a")                         # 中＝3 個 UTF-8 位元組
        t.encode("ascii")

    def test_empty_lines_are_not_stored(self):
        r = CLog()
        r.write("\n\n\x1b[0m\nx\n\n")
        self.assertEqual(r.read()["lines"], [(1, "x")])

    def test_overlong_line_is_truncated_and_the_rest_discarded_until_newline(self):
        r = CLog()
        r.write("y" * 500 + "\nshort\n")
        got = r.read()["lines"]
        self.assertEqual(len(got[0][1]), MAX_LINE)
        self.assertEqual(got[1], (2, "short"))

    def test_pieces_across_writes_join_into_one_line(self):
        r = CLog()
        for piece in ("I (1) ", "tag: ", "msg", "\x1b", "[0m", "\n"):
            r.write(piece)
        self.assertEqual(r.read()["lines"], [(1, "I (1) tag: msg")])

    def test_lock_is_taken_around_write_and_read(self):
        r = CLog()
        calls = []
        lock, unlock = LOCKFN(lambda c: calls.append("l")), LOCKFN(lambda c: calls.append("u"))
        r.lib.molt_logring_set_lock(ctypes.byref(r.r), lock, unlock, None)
        r.write("a\n")
        r.read()
        self.assertEqual("".join(calls), "lulu")


class CMatchesPython(unittest.TestCase):
    def test_random_streams_agree(self):
        rng = random.Random(7)
        alphabet = ["a", "b", " ", "\n", "\n", "\r", "\x1b[0;31m", "\x1b", "[", "m", "中", "\t", "z" * 60, "q" * 250]
        for round_ in range(40):
            cap = rng.choice([1024, 1500, 4096])
            c, p = CLog(cap=cap, epoch=77), LogRing(cap=cap, epoch=77)
            for _ in range(rng.randint(20, 400)):
                piece = rng.choice(alphabet) if rng.random() < 0.9 else "line %d\n" % rng.randint(0, 99999)
                c.write(piece)
                p.write(piece)
                if rng.random() < 0.15:
                    after = rng.choice([-1, 0, 1, 5, p.next_seq - 2, p.next_seq - 1, p.next_seq + 3])
                    n = rng.choice([1, 3, 40])
                    tc = rng.choice([100, 600, 2400])
                    ep = rng.choice([0, 77, 78])
                    self.assertEqual(c.read(after, n, tc, epoch=ep), p.read(after, n, tc, epoch=ep), (round_, cap, after, n, tc, ep))
            self.assertEqual(c.read(0, 40, 4096), p.read(0, 40, 4096))


if __name__ == "__main__":
    unittest.main()
