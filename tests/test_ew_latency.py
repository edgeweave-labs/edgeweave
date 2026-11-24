"""互動延遲的累計器（firmware/ew_system/ew_latency.c，可攜純函式）：編成 .so 用 ctypes 驗桶界、記樣本、取走與歸零。
桶界、種類與階段的名字讀契約（contract/capabilities.toml 的 [latency]、LatKind、LatPhase），這裡不抄數字；接進系統層與電源紀錄的行為在 tests/test_interaction_latency.py、
tests/test_metalio_power_phase1.py。百分位不在裝置上算（hub/nodehealth.py，tests/test_node_health.py）。
"""
import ctypes
import unittest

import contract
from tests.support import build

C = contract.base()
BOUNDS = C["latency"]["bounds_ms"]
NB = len(BOUNDS) + 1
KINDS, PHASES = C["enums"]["LatKind"], C["enums"]["LatPhase"]


def hist_of(*samples):
    """這些毫秒樣本該有的直方圖（照契約的桶界，獨立於 C 的實作）。"""
    h = [0] * NB
    for ms in samples:
        h[sum(1 for b in BOUNDS if ms >= b)] += 1
    return h


class Stat(ctypes.Structure):
    _fields_ = [("hist", ctypes.c_uint32 * NB), ("max", ctypes.c_uint32)]


class Record(ctypes.Structure):                      # node_lat_record
    _fields_ = [("stat", (Stat * len(PHASES)) * len(KINDS))]


class Latency(ctypes.Structure):                     # ew_latency
    _fields_ = [("fresh", Record), ("sent", Record)]


def lib():
    L = ctypes.CDLL(str(build("build/libew_latency.so")))
    L.ew_latency_init.argtypes = [ctypes.POINTER(Latency)]
    L.ew_latency_bucket.argtypes = [ctypes.c_uint32]
    L.ew_latency_bucket.restype = ctypes.c_uint
    L.ew_latency_add.argtypes = [ctypes.POINTER(Latency), ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
    L.ew_latency_add_interaction.argtypes = [ctypes.POINTER(Latency), ctypes.c_int] + [ctypes.c_uint32] * 4
    L.ew_latency_take.argtypes = [ctypes.POINTER(Latency), ctypes.POINTER(Record)]
    L.ew_latency_commit.argtypes = [ctypes.POINTER(Latency)]
    return L


class Acc:
    def __init__(self):
        self.L = lib()
        self.l = Latency()
        self.L.ew_latency_init(ctypes.byref(self.l))

    def add(self, kind, phase, ms):
        self.L.ew_latency_add(ctypes.byref(self.l), KINDS.index(kind), PHASES.index(phase), ms)

    def interaction(self, kind, t_in, drawn, start, end):
        self.L.ew_latency_add_interaction(ctypes.byref(self.l), KINDS.index(kind), t_in, drawn, start, end)

    def take(self):
        r = Record()
        self.L.ew_latency_take(ctypes.byref(self.l), ctypes.byref(r))
        return {(k, p): {"hist": list(r.stat[i][j].hist), "max": r.stat[i][j].max} for i, k in enumerate(KINDS) for j, p in enumerate(PHASES)
                if any(r.stat[i][j].hist)}

    def commit(self):
        self.L.ew_latency_commit(ctypes.byref(self.l))


class Buckets(unittest.TestCase):
    def test_the_bucket_edges_come_from_the_contract(self):
        L = lib()
        for i, b in enumerate(BOUNDS):
            self.assertEqual(L.ew_latency_bucket(b - 1), i, b)                 # 第 i 桶放 [bounds[i-1], bounds[i])
            self.assertEqual(L.ew_latency_bucket(b), i + 1, b)
        self.assertEqual(L.ew_latency_bucket(0), 0)
        self.assertEqual(L.ew_latency_bucket(10 ** 9), NB - 1)                 # 最後一桶沒有上界
        self.assertEqual(L.ew_latency_bucket(0xFFFFFFFF), NB - 1)

    def test_the_record_layout_matches_the_c_struct(self):
        self.assertEqual(ctypes.sizeof(Record), len(KINDS) * len(PHASES) * (NB + 1) * 4)


class Accumulate(unittest.TestCase):
    def test_count_and_max_per_kind_and_phase(self):
        a = Acc()
        for ms in (10, 60, 60, 3600):
            a.add("key", "draw", ms)
        a.add("tap", "epd", 650)
        got = a.take()
        self.assertEqual(got[("key", "draw")], {"hist": hist_of(10, 60, 60, 3600), "max": 3600})
        self.assertEqual(got[("tap", "epd")], {"hist": hist_of(650), "max": 650})
        self.assertEqual(len(got), 2)                                          # 沒有樣本的組合不出現

    def test_one_interaction_is_three_phases_from_four_timestamps(self):
        a = Acc()
        a.interaction("swipe", 1000, 1080, 1580, 2230)
        got = a.take()
        self.assertEqual({k: v["max"] for k, v in got.items()}, {("swipe", "draw"): 80, ("swipe", "queue"): 500, ("swipe", "epd"): 650})

    def test_the_millisecond_clock_wraps_and_disordered_timestamps_count_as_zero(self):
        a = Acc()
        a.interaction("tap", 0xFFFFFFF0, 0x00000010, 0x00000020, 0x00000030)   # 計時器繞回：差仍是 32、16、16
        a.interaction("tap", 500, 400, 400, 400)                               # 時間點亂序：記 0，不是 4 秒多
        got = a.take()
        self.assertEqual(got[("tap", "draw")]["max"], 32)
        self.assertEqual(got[("tap", "draw")]["hist"], hist_of(32, 0))
        self.assertEqual(got[("tap", "epd")]["hist"], hist_of(16, 0))

    def test_an_unknown_kind_or_phase_is_ignored(self):
        a = Acc()
        a.L.ew_latency_add(ctypes.byref(a.l), len(KINDS), 0, 5)
        a.L.ew_latency_add(ctypes.byref(a.l), 0, len(PHASES), 5)
        a.L.ew_latency_add(ctypes.byref(a.l), -1, 0, 5)
        self.assertEqual(a.take(), {})


class TakeAndCommit(unittest.TestCase):
    def test_take_without_commit_keeps_the_data_and_adds_the_new(self):
        a = Acc()
        a.add("tap", "draw", 10)
        self.assertEqual(a.take()[("tap", "draw")], {"hist": hist_of(10), "max": 10})
        a.add("tap", "draw", 900)                                              # 上一份沒送成功：下一份是兩次的和
        self.assertEqual(a.take()[("tap", "draw")], {"hist": hist_of(10, 900), "max": 900})

    def test_commit_clears_only_what_was_taken(self):
        a = Acc()
        a.add("tap", "draw", 10)
        a.take()
        a.add("tap", "draw", 120)                                              # 送的時候又有新的一次
        a.commit()
        self.assertEqual(a.take()[("tap", "draw")], {"hist": hist_of(120), "max": 120})

    def test_commit_then_take_is_empty(self):
        a = Acc()
        a.add("unlock", "epd", 700)
        a.take()
        a.commit()
        self.assertEqual(a.take(), {})
        a.commit()                                                             # 重複 commit 沒有副作用
        self.assertEqual(a.take(), {})

    def test_max_is_kept_across_a_failed_report(self):
        a = Acc()
        a.add("key", "queue", 3000)
        a.take()
        a.add("key", "queue", 40)
        self.assertEqual(a.take()[("key", "queue")]["max"], 3000)


if __name__ == "__main__":
    unittest.main()
