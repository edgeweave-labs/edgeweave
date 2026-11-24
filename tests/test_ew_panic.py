"""當機紀錄的文字（firmware/ew_system/panic_record.c，可攜純函式）：編成 .so 用 ctypes 驗。接線（core dump → 摘要 → log）在 FirmwareWiring，用原始碼釘住。"""
import ctypes
import re
import unittest
from pathlib import Path

from tests.support import ROOT, build

BT_MAX, LINE, LINES = 16, 120, 6


class PanicIn(ctypes.Structure):
    _fields_ = [("task", ctypes.c_char_p), ("cause", ctypes.c_uint32), ("pc", ctypes.c_uint32), ("vaddr", ctypes.c_uint32),
                ("bt", ctypes.c_uint32 * BT_MAX), ("depth", ctypes.c_uint32), ("corrupted", ctypes.c_int),
                ("app_sha", ctypes.c_char_p), ("reset", ctypes.c_char_p)]


def lib():
    L = ctypes.CDLL(str(build("build/libew_panic.so")))
    L.ew_panic_format.restype = ctypes.c_int
    L.ew_panic_format.argtypes = [ctypes.POINTER(PanicIn), ctypes.c_char_p, ctypes.c_int]
    L.ew_panic_cause_name.restype = ctypes.c_char_p
    L.ew_panic_cause_name.argtypes = [ctypes.c_uint32]
    return L


def fmt(max_lines=LINES, **kw):
    bt = kw.pop("bt", [])
    p = PanicIn(depth=len(bt), **kw)
    for i, a in enumerate(bt):
        p.bt[i] = a
    buf = ctypes.create_string_buffer(LINE * LINES)
    n = lib().ew_panic_format(ctypes.byref(p), buf, max_lines)
    return [buf.raw[i * LINE:(i + 1) * LINE].split(b"\0")[0].decode() for i in range(n)]


class PanicText(unittest.TestCase):
    BASE = dict(task=b"ui", cause=28, pc=0x4200AB12, vaddr=0x10, app_sha=b"1a2b3c4d", reset=b"panic")

    def test_first_line_names_the_task_the_cause_and_the_pc(self):
        out = fmt(bt=[0x4200AB12, 0x42001234], **self.BASE)
        self.assertEqual(out[0], "task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d")
        self.assertEqual(out[1], "bt 0x4200ab12 0x42001234")

    def test_backtrace_is_split_into_lines_of_six_addresses(self):
        out = fmt(bt=[0x42000000 + i for i in range(16)], **self.BASE)
        self.assertEqual(len(out), 4)                                 # 1 行摘要＋16 個位址分 3 行（6、6、4）
        self.assertEqual([l.count("0x") for l in out[1:]], [6, 6, 4])
        for line in out:
            self.assertLess(len(line), LINE)
        self.assertEqual(re.findall(r"0x[0-9a-f]{8}", " ".join(out[1:])), ["0x%08x" % (0x42000000 + i) for i in range(16)])

    def test_a_corrupted_backtrace_says_so_once(self):
        out = fmt(bt=[0x42000001, 0x42000002], corrupted=1, **self.BASE)
        self.assertEqual(" ".join(out).count("(corrupted)"), 1)
        self.assertIn("(corrupted)", out[1])
        none = fmt(bt=[], corrupted=1, **self.BASE)
        self.assertEqual(none[1], "bt (none) (corrupted)")

    def test_no_backtrace_is_still_one_line(self):
        self.assertEqual(fmt(bt=[], **self.BASE)[1], "bt (none)")

    def test_unknown_names_are_safe_and_never_overflow(self):
        out = fmt(bt=[1], task=b"a b,\"c\nverylongtasknamethatdoesnotfit", cause=999, pc=1, vaddr=2, app_sha=None, reset=None)
        self.assertRegex(out[0], r"^task=a\?b\?\?c\?verylongtask\w* cause=999 cause pc=0x00000001 vaddr=0x00000002 reset=\? app=\?$")
        self.assertNotIn("\n", out[0])
        self.assertEqual(fmt(max_lines=0, **self.BASE), [])
        self.assertEqual(len(fmt(max_lines=2, bt=[1] * 16, **self.BASE)), 2)          # max 夾住

    def test_cause_names(self):
        L = lib()
        self.assertEqual(L.ew_panic_cause_name(29), b"StoreProhibited")
        self.assertEqual(L.ew_panic_cause_name(0), b"IllegalInstruction")
        self.assertEqual(L.ew_panic_cause_name(7), b"cause")

    def test_source_is_portable(self):
        for name in ("panic_record.c", "panic_record.h"):
            text = re.sub(r"/\*.*?\*/", "", (ROOT / "firmware" / "ew_system" / name).read_text(encoding="utf-8"), flags=re.S)
            for bad in (r"esp_", r"freertos", r"FreeRTOS", r"molt", r"driver/"):
                self.assertIsNone(re.search(bad, text), (name, bad))


class FirmwareWiring(unittest.TestCase):
    """ESP-IDF 在這裡編不了，接線用原始碼釘住（同 tests/test_metalio_power.py 的做法）。"""
    IDF = ROOT / "firmware" / "idf" / "metalio"

    def read(self, rel):
        return (self.IDF / rel).read_text(encoding="utf-8")

    def test_core_dump_goes_to_the_existing_partition_without_touching_the_ota_slots(self):
        rows = {}
        for line in self.read("partitions.csv").splitlines():
            if line.strip() and not line.startswith("#"):
                name, typ, sub, off, size = [c.strip().rstrip(",") for c in line.split(",")[:5]]
                rows[name] = (typ, sub, int(off, 16), int(size, 16))
        self.assertEqual(rows["coredump"][:2], ("data", "coredump"))
        off, size = rows["coredump"][2:]
        self.assertEqual(size, 0x10000)                               # 64 KB
        self.assertLessEqual(off + size, 16 * 1024 * 1024)            # 在 16 MB flash 之內
        for name, (typ, sub, o, sz) in rows.items():
            if name != "coredump":
                self.assertTrue(o + sz <= off or o >= off + size, name)        # 不和任何分區重疊
        self.assertEqual((rows["ota_0"][3], rows["ota_1"][3], rows["factory"][3]), (0x380000, 0x380000, 0x300000))   # OTA 槽大小沒動
        d = self.read("sdkconfig.defaults")
        for opt in ("CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH=y", "CONFIG_ESP_COREDUMP_DATA_FORMAT_ELF=y", "CONFIG_ESP_COREDUMP_CHECKSUM_CRC32=y",
                    "CONFIG_ESP_COREDUMP_MAX_TASKS_NUM=32", "CONFIG_ESP_COREDUMP_STACK_SIZE=1792", "CONFIG_ESP_COREDUMP_FLASH_NO_OVERWRITE=y"):
            self.assertIn(opt, d)
        self.assertIn("espcoredump", self.read("main/CMakeLists.txt"))

    def test_the_summary_is_reported_first_thing_after_the_log_is_up_and_the_hub_reads_the_same_tag(self):
        a = self.read("main/app_main.cpp")
        i = a.index("ew_compat_init();  //")
        self.assertIn("panic_main_report();", a[i:i + 400])
        self.assertLess(a.index("panic_main_report();"), a.index("drill_panic_at_boot();"))
        p = self.read("main/panic_main.cpp")
        tag = re.search(r'kTag = "(\w+)"', p).group(1)
        import hub.nodehealth as nh
        self.assertEqual(nh.PANIC_TAG, " %s: " % tag)
        self.assertIn("esp_core_dump_get_summary(", p)
        self.assertIn("ew_panic_format(", p)
        self.assertLess(p.index("ew_panic_format("), p.index("esp_core_dump_image_erase();"))    # 讀完才擦
        self.assertIn("panic_main.cpp", self.read("main/CMakeLists.txt"))


if __name__ == "__main__":
    unittest.main()
