"""IDF 序列埠當機文字要接上既有的 decode_panic，不另寫一套查 ELF／addr2line。

解析器是 crashdecode.parse_idf_panic(text)；解碼是 crashdecode.decode_idf_panic(firmware_dir, text, tool=None)。
回傳形狀與 decode_panic 相同。app 是 log 裡那行 ELF file SHA256 的完整 64 字小寫 sha。
"""
import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from hub import crashdecode
from tests.support_fw import fake_addr2line

PC, PC2 = "0x42001234", "0x4200abcd"
SP, SP2 = "0x3fca1230", "0x3fca1260"
PS, A0 = "0x00060c30", "0x8200abcd"
SHA_A, SHA_B = "ab" * 32, "cd" * 32
ELF = b"\x7fELF serial panic sample\n" + bytes(range(64))
REAL = hashlib.sha256(ELF).hexdigest()


def image_with_elf_sha(elf_sha):
    head = bytearray(208)
    head[0] = 0xE9
    head[176:208] = bytes.fromhex(elf_sha)
    return bytes(head)


def block(sha=None, corrupted=False):
    lines = []
    if sha:
        lines.append("ELF file SHA256: " + sha)
    lines.append("Guru Meditation Error: Core  0 panic'ed (LoadProhibited). Exception was unhandled.")
    lines.append("Core  0 register dump:")
    lines.append("PC      : %s  PS      : %s  A0      : %s  A1      : %s" % (PC, PS, A0, SP))
    mark = " |<-CORRUPTED" if corrupted else ""
    lines.append("Backtrace: %s:%s %s:%s%s" % (PC, SP, PC2, SP2, mark))
    return "\n".join(lines)


def mixed(sha, corrupted=False):
    return ("I (1) boot: hello\n" + block(sha, corrupted) +
            "\nRebooting...\nI (100) edgeweave: EdgeWeave started\nBacktrace: 0x40000001:0x3fca0000\n")


class ParseIdfPanic(unittest.TestCase):
    def parse(self, text):
        fn = getattr(crashdecode, "parse_idf_panic", None)
        self.assertTrue(callable(fn), "parse_idf_panic")
        return fn(text)

    def test_a_backtrace_in_the_middle_of_a_log_keeps_only_code_addresses(self):
        p = self.parse(mixed(SHA_A))
        self.assertEqual(p["pc"], PC)
        self.assertEqual(p["app"], SHA_A)
        self.assertFalse(p["corrupted"])
        self.assertEqual(crashdecode.addresses(p), [PC, PC2])

    def test_a_corrupted_backtrace_is_marked_and_the_marker_is_not_an_address(self):
        p = self.parse(mixed(SHA_A, corrupted=True))
        self.assertTrue(p["corrupted"])
        self.assertEqual(crashdecode.addresses(p), [PC, PC2])
        self.assertNotIn("CORRUPTED", " ".join(p["bt"]))

    def test_without_an_elf_sha_line_the_app_is_empty(self):
        p = self.parse("I (1) boot: hello\n" + block(None) + "\nRebooting...\n")
        self.assertIsNone(p["app"])
        self.assertEqual(p["pc"], PC)
        self.assertEqual(crashdecode.addresses(p), [PC, PC2])

    def test_abort_uses_the_pc_on_that_line_and_a_sha_after_reboot_does_not_count(self):
        abort = ("ELF file SHA256: %s\nabort() was called at PC %s on core 0\nBacktrace: %s:%s %s:%s\n"
                 % (SHA_A, PC, PC, SP, PC2, SP2))
        p = self.parse(abort + "Rebooting...\nELF file SHA256: %s\n" % SHA_B)
        self.assertEqual((p["pc"], p["app"]), (PC, SHA_A))
        self.assertEqual(crashdecode.addresses(p), [PC, PC2])

    def test_sha_hex_is_lowercase_and_a_log_with_no_panic_has_no_addresses(self):
        p = self.parse(block(SHA_A.upper()))
        self.assertEqual(p["app"], SHA_A)
        quiet = self.parse("I (1) edgeweave: started\nELF file SHA256: %s\n" % SHA_A)
        self.assertIsNone(quiet["pc"])
        self.assertEqual(crashdecode.addresses(quiet), [])

    def test_the_next_boot_banner_ends_the_block(self):
        text = block(SHA_A) + "\nESP-ROM:esp32s3-20210327\nBacktrace: 0x40000001:0x3fca0000\n"
        p = self.parse(text)
        self.assertEqual(crashdecode.addresses(p), [PC, PC2])


class DecodeIdfPanic(unittest.TestCase):
    def setUp(self):
        self.td = Path(tempfile.mkdtemp(prefix="ew-serial-panic-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.td, True)
        self.fw = self.td / "firmware"
        self.tool = fake_addr2line(self.td, {
            PC: [("app_main", "/proj/main/main.c:40")],
            PC2: [("panic_abort", "/idf/components/esp_system/panic.c:80")],
        })

    def decode(self, text):
        fn = getattr(crashdecode, "decode_idf_panic", None)
        self.assertTrue(callable(fn), "decode_idf_panic")
        return fn(self.fw, text, tool=str(self.tool))

    def test_no_sha_reuses_the_no_app_result_and_does_not_run_addr2line(self):
        d = self.decode("I (1) boot: hello\n" + block(None) + "\nRebooting...\n")
        self.assertEqual(d["state"], "no_app")
        self.assertIn("沒有 app sha", d["reason"])
        self.assertEqual(d["frames"], [])
        self.assertEqual(d["addrs"], [PC, PC2])
        self.assertFalse((self.td / "addr2line.calls").exists())

    def test_a_stored_elf_decodes_pc_first_through_the_existing_tool(self):
        elf = self.td / "app.elf"
        elf.write_bytes(ELF)
        stored = crashdecode.store_elf(self.fw, image_with_elf_sha(REAL), elf, "s3", "v1", clock=lambda: 1.0)
        self.assertEqual(stored["state"], "stored")
        d = self.decode(mixed(REAL))
        self.assertEqual((d["state"], d["app"], d["elf"]), ("ok", REAL, REAL))
        self.assertEqual(d["frames"][0]["addr"], PC)
        self.assertEqual(d["frames"][0]["func"], "app_main")
        self.assertEqual(d["frames"][0]["line"], 40)
        self.assertTrue(str(d["frames"][0]["file"]).endswith("main.c"))
        self.assertEqual([f["func"] for f in d["frames"]], ["app_main", "panic_abort"])
        call = (self.td / "addr2line.calls").read_text(encoding="utf-8").splitlines()[0]
        import json
        args = json.loads(call)
        self.assertEqual(args[args.index("-e") + 2:], [PC, PC2])

    def test_a_riscv_chip_is_refused_without_calling_addr2line(self):
        for banner in ("esp32c3", "ESP32C6", "esp32p4"):
            calls = self.td / "addr2line.calls"
            if calls.exists():
                calls.unlink()
            d = self.decode("ESP-ROM:%s-20210327\n" % banner + block(SHA_A))
            self.assertIn("不支援這種晶片", d.get("reason") or "", banner)
            self.assertNotEqual(d["state"], "ok", banner)
            self.assertEqual(d["frames"], [], banner)
            self.assertEqual(d["addrs"], [PC, PC2], banner)
            self.assertFalse(calls.exists(), banner)

    def test_a_log_with_no_panic_has_nothing_to_decode(self):
        d = self.decode("I (1) edgeweave: started\nELF file SHA256: %s\n" % REAL)
        self.assertEqual(d["state"], "no_addr")
        self.assertEqual(d["frames"], [])
        self.assertFalse((self.td / "addr2line.calls").exists())
