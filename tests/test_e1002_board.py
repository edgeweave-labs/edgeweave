"""reTerminal E1002（Seeed，V1.2）的板子層守衛（SPEC-E1002 A1–A5）。

韌體在主機上跑不了，所以：
- 純函式（色名→面板索引、4 bit 打包、SHT40、電池、按鍵狀態機）編成 build/libe1002_logic.so 用 ctypes 驗，數值取自官方資料（出處在 SOURCE.md）；
- 腳位、初始化序列、BUSY 極性、刷新順序、睡眠喚醒來源、分區表用原始碼釘住。釘的數字都是「再打一次」的原文（不是從被測檔案讀出來再比對自己），
  所以有人把腳位、位元組或順序改錯，這裡會失敗。
- 節點核心在 800×480 上的行為（存檔還原、快照、三顆鍵、LED、蜂鳴器）用 Linux 版節點測：tests/test_e1002_node.py。
"""
import ctypes
import re
import tomllib
import unittest
from pathlib import Path

from tests.support import ROOT, build

IDF = ROOT / "firmware" / "idf" / "e1002"
BOARD = IDF / "components" / "e1002_board"
TOML = ROOT / "boards" / "seeed-reterminal-e1002.toml"

# SPEC-E1002「已查證的硬體事實」的腳位表（以原理圖 V1.2 為準，SY6974B 改正為 I2C1），在這裡獨立再打一次。
SPEC_PINS = {
    "SCK": 7, "MISO": 8, "MOSI": 9, "EPD_CS": 10, "EPD_DC": 11, "EPD_RST": 12, "EPD_BUSY": 13,
    "SD_CS": 14, "SD_DET": 15, "SD_EN": 16,
    "KEY0": 3, "KEY1": 4, "KEY2": 5, "BOOT": 0,
    "LED": 6, "BUZZER": 45, "VBAT_ADC": 1, "VBAT_EN": 21,
    "I2C0_SDA": 19, "I2C0_SCL": 20, "I2C1_SDA": 39, "I2C1_SCL": 40,
    "UART0_TX": 43, "UART0_RX": 44,
}

# Seeed_GFX@592af1f TFT_Drivers/ED2208_Init.h 的 writecommand／writedata，逐條再打一次（不含重置與最後的 04）。
GFX_INIT = [
    (0xAA, [0x49, 0x55, 0x20, 0x08, 0x09, 0x18]),
    (0x01, [0x3F, 0x00, 0x32, 0x2A, 0x0E, 0x2A]),
    (0x00, [0x5F, 0x69]),
    (0x03, [0x00, 0x54, 0x00, 0x44]),
    (0x05, [0x40, 0x1F, 0x1F, 0x2C]),
    (0x06, [0x6F, 0x1F, 0x16, 0x25]),
    (0x08, [0x6F, 0x1F, 0x1F, 0x22]),
    (0x13, [0x00, 0x04]),
    (0x30, [0x02]),
    (0x41, [0x00]),
    (0x50, [0x3F]),
    (0x60, [0x02, 0x00]),
    (0x61, [0x03, 0x20, 0x01, 0xE0]),
    (0x82, [0x1E]),
    (0x84, [0x01]),
    (0x86, [0x00]),
    (0xE3, [0x2F]),
    (0xE0, [0x00]),
    (0xE6, [0x00]),
]


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def code(path):
    return strip_comments(Path(path).read_text(encoding="utf-8"))


def toml_board():
    return tomllib.loads(TOML.read_text(encoding="utf-8"))


def lib():
    L = ctypes.CDLL(str(build("build/libe1002_logic.so")))
    L.e1002_panel_index.restype = ctypes.c_uint8
    L.e1002_panel_index.argtypes = [ctypes.c_char_p]
    L.e1002_build_map.restype = ctypes.c_uint
    L.e1002_build_map.argtypes = [ctypes.POINTER(ctypes.c_char_p), ctypes.c_uint, ctypes.c_char_p]
    L.e1002_pack_pixels.restype = ctypes.c_size_t
    L.e1002_pack_pixels.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_char_p]
    L.e1002_align_window.restype = ctypes.c_int
    L.e1002_align_window.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.POINTER(Rect)]
    L.e1002_window_params.restype = None
    L.e1002_window_params.argtypes = [ctypes.POINTER(Rect), ctypes.c_char_p]
    L.e1002_pack_window.restype = ctypes.c_size_t
    L.e1002_pack_window.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(Rect), ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
    L.e1002_sht40_crc8.restype = ctypes.c_uint8
    L.e1002_sht40_crc8.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    L.e1002_sht40_convert.restype = ctypes.c_int
    L.e1002_battery_percent.restype = ctypes.c_uint8
    L.e1002_battery_percent.argtypes = [ctypes.c_uint32]
    L.e1002_vbat_mv.restype = ctypes.c_uint32
    L.e1002_vbat_mv.argtypes = [ctypes.c_uint32]
    return L


class Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("w", ctypes.c_int), ("h", ctypes.c_int)]


class Key(ctypes.Structure):
    _fields_ = [("stable", ctypes.c_uint8), ("cand", ctypes.c_uint8), ("long_sent", ctypes.c_uint8), ("consumed", ctypes.c_uint8),
                ("cand_ms", ctypes.c_uint32), ("down_ms", ctypes.c_uint32)]


def build_map(L, names):
    arr = (ctypes.c_char_p * max(1, len(names)))(*[n.encode() for n in names])
    m = ctypes.create_string_buffer(16)
    bad = L.e1002_build_map(arr, len(names), m)
    return bad, list(m.raw)


class PanelColors(unittest.TestCase):
    """面板色索引：Zephyr dts color-palette 0 黑、1 白、2 黃、3 紅、4 保留、5 藍、6 綠。"""

    def test_names_map_to_the_panels_indices(self):
        L = lib()
        got = {n: L.e1002_panel_index(n.encode()) for n in ("black", "white", "yellow", "red", "blue", "green")}
        self.assertEqual(got, {"black": 0, "white": 1, "yellow": 2, "red": 3, "blue": 5, "green": 6})

    def test_index_4_is_reserved_and_never_produced_and_unknown_names_are_invalid(self):
        L = lib()
        produced = {L.e1002_panel_index(n.encode()) for n in ("black", "white", "yellow", "red", "blue", "green", "gray", "key", "", "Black")}
        self.assertNotIn(4, produced)
        for n in ("gray", "key", "", "Black", "orange"):
            self.assertEqual(L.e1002_panel_index(n.encode()), 0xFF, n)
        self.assertEqual(L.e1002_panel_index(None), 0xFF)

    def test_every_palette_name_in_the_board_file_is_known_and_the_map_is_exact(self):
        L = lib()
        palette = next(c["spec"]["palette"] for c in toml_board()["capability"] if c["kind"] == "display.scene")
        self.assertEqual(sorted(palette), ["black", "blue", "green", "red", "white", "yellow"])
        bad, m = build_map(L, palette)
        self.assertEqual(bad, 0)
        want = {"white": 1, "black": 0, "red": 3, "yellow": 2, "green": 6, "blue": 5}
        self.assertEqual(m[:len(palette)], [want[n] for n in palette])

    def test_a_color_the_panel_does_not_have_is_counted_not_silently_shown_as_white(self):
        L = lib()
        bad, m = build_map(L, ["white", "black", "gray", "red"])
        self.assertEqual(bad, 1)
        self.assertEqual(m[1], 0)                       # 認得的照常
        bad2, _ = build_map(L, ["white"] * 17)          # 超過 16 個索引放不進 4 bit
        self.assertEqual(bad2, 1)


class PixelPacking(unittest.TestCase):
    """DTM 之後：一個 byte 兩像素、每像素 4 bit、高 nibble 在左（Seeed_GFX EPD_PUSH_NEW_COLORS；Zephyr pack_i4_nibble）。"""

    def pack(self, L, idx, palette):
        _, m = build_map(L, palette)
        out = ctypes.create_string_buffer(len(idx) // 2)
        n = L.e1002_pack_pixels(bytes(idx), len(idx), bytes(m), out)
        return n, out.raw[:n]

    def test_left_pixel_is_the_high_nibble(self):
        L = lib()
        pal = ["white", "black", "red", "yellow", "green", "blue"]
        n, out = self.pack(L, [0, 1, 1, 0, 2, 5, 4, 3], pal)       # white black | black white | red blue | green yellow
        self.assertEqual(n, 4)
        self.assertEqual(out, bytes([0x10, 0x01, 0x35, 0x62]))
        n, out = self.pack(L, [1, 0], pal)
        self.assertEqual(out, bytes([0x01]))                         # 左黑右白 → 0x01，不是 0x10

    def test_a_full_800x480_picture_is_192000_bytes_with_no_row_padding(self):
        L = lib()
        pal = ["white", "black", "red", "yellow", "green", "blue"]
        w, h = 800, 480
        idx = bytes((x * 6 // w) % 6 for y in range(h) for x in range(w))   # 六條直條
        _, m = build_map(L, pal)
        out = ctypes.create_string_buffer(w * h // 2)
        self.assertEqual(L.e1002_pack_pixels(idx, w * h, bytes(m), out), 192000)
        row = out.raw[:400]
        self.assertEqual(row, out.raw[400 * 479:400 * 480])         # 每列相同、列寬 400 bytes
        self.assertEqual(row[0], 0x11)                               # 最左：white white
        self.assertEqual(row[-1], 0x55)                              # 最右：blue blue

    def test_the_test_card_stripes_use_the_panels_black_white_yellow_red_blue_green_order(self):
        # 板子層的測試圖由左到右：黑、白、黃、紅、藍、綠（面板索引 0 1 2 3 5 6）
        L = lib()
        names = ["black", "white", "yellow", "red", "blue", "green"]
        self.assertEqual([L.e1002_panel_index(n.encode()) for n in names], [0, 1, 2, 3, 5, 6])
        src = re.sub(r"\s+", " ", code(BOARD / "board_display.cpp"))
        self.assertIn('kStripes[6] = {"black", "white", "yellow", "red", "blue", "green"}', src)
        self.assertIn("x * 6 / ED2208_WIDTH", src)                  # 六等分，由左到右


class Sensors(unittest.TestCase):
    def raw(self, t, h):
        L = lib()
        tb, hb = bytes([t >> 8, t & 255]), bytes([h >> 8, h & 255])
        return tb + bytes([L.e1002_sht40_crc8(tb, 2)]) + hb + bytes([L.e1002_sht40_crc8(hb, 2)])

    def test_sensirion_crc_example(self):
        L = lib()
        self.assertEqual(L.e1002_sht40_crc8(bytes([0xBE, 0xEF]), 2), 0x92)       # Sensirion 資料手冊的範例：0xBEEF → 0x92

    def test_conversion_formulas(self):
        L = lib()
        t, h = ctypes.c_float(), ctypes.c_float()
        r = self.raw(0x6666, 0x7333)
        self.assertEqual(L.e1002_sht40_convert(r, ctypes.byref(t), ctypes.byref(h)), 0)
        self.assertAlmostEqual(t.value, -45 + 175 * 0x6666 / 65535, places=3)    # 25.0 °C
        self.assertAlmostEqual(t.value, 25.0, places=2)
        self.assertAlmostEqual(h.value, -6 + 125 * 0x7333 / 65535, places=3)

    def test_humidity_is_clamped_and_a_bad_crc_leaves_the_outputs_alone(self):
        L = lib()
        t, h = ctypes.c_float(7.0), ctypes.c_float(8.0)
        self.assertEqual(L.e1002_sht40_convert(self.raw(0x6666, 0xFFFF), ctypes.byref(t), ctypes.byref(h)), 0)
        self.assertEqual(h.value, 100.0)
        self.assertEqual(L.e1002_sht40_convert(self.raw(0x6666, 0x0000), ctypes.byref(t), ctypes.byref(h)), 0)
        self.assertEqual(h.value, 0.0)
        t2, h2 = ctypes.c_float(7.0), ctypes.c_float(8.0)
        bad = bytearray(self.raw(0x6666, 0x7333))
        bad[2] ^= 1
        self.assertEqual(L.e1002_sht40_convert(bytes(bad), ctypes.byref(t2), ctypes.byref(h2)), -1)
        self.assertEqual((t2.value, h2.value), (7.0, 8.0))
        bad = bytearray(self.raw(0x6666, 0x7333))
        bad[5] ^= 1
        self.assertEqual(L.e1002_sht40_convert(bytes(bad), ctypes.byref(t2), ctypes.byref(h2)), -1)

    def test_battery_is_twice_the_pin_voltage_and_percent_is_a_straight_line(self):
        L = lib()
        self.assertEqual(L.e1002_vbat_mv(2000), 4000)            # 10K／10K 分壓
        self.assertEqual([L.e1002_battery_percent(m) for m in (3000, 3300, 3750, 4200, 4300)], [0, 0, 50, 100, 100])


class KeysDuringRefresh(unittest.TestCase):
    """面板刷新約 20 秒、核心被阻塞在 display_present_ex 裡，期間沒有人輪詢按鍵。板子層要在等 BUSY 的時候自己取樣、事件排隊，刷完核心再取。
    取樣與 GPIO 在 ESP-IDF 底下，主機上編不了，這裡檢查原始碼的結構（真機要看按鍵在刷新期間按下去、刷完之後 Hub 有收到）。"""

    def test_the_busy_wait_calls_a_hook_every_poll_and_the_display_installs_the_key_sampler_around_every_refresh(self):
        drv = code(BOARD / "ed2208.c")
        body = re.search(r"static uint32_t wait_idle\(.*?\n}\n", drv, flags=re.S).group(0)
        self.assertRegex(body, r"g_idle_hook\s*!=\s*NULL")
        self.assertRegex(body, r"g_idle_hook\(\)")
        self.assertIn("void ed2208_set_idle_hook(void (*hook)(void))", code(BOARD / "ed2208.h"))
        disp = code(BOARD / "board_display.cpp")
        refresh = re.search(r"int refresh\(.*?\n}\n", disp, flags=re.S).group(0)
        self.assertRegex(refresh, r"ed2208_set_idle_hook\(keys_sample\)[\s\S]*ed2208_refresh[\s\S]*ed2208_set_idle_hook\(nullptr\)")

    def test_sampling_and_polling_share_one_event_queue_and_it_holds_several_presses(self):
        keys = code(BOARD / "board_keys.cpp")
        self.assertRegex(keys, r"void keys_sample\(\)")
        poll = re.search(r"bool keys_poll\(.*?\n}\n", keys, flags=re.S).group(0)
        self.assertIn("keys_sample();", poll)                                  # 輪詢也是先取樣再從佇列取
        self.assertRegex(keys, r"g_ready")                                     # keys_init 之前取樣不做事
        q = int(re.search(r"constexpr int kQueue = (\d+);", keys).group(1))
        self.assertGreaterEqual(q, 3 * 8)                                      # 一下＝down／up／click 三個事件，至少放得下連按 8 下


class Keys(unittest.TestCase):
    """按鍵：去彈跳 30 ms；按住 800 ms 發一次 long；放開發 up，沒發過 long 就再發 click。"""

    def run_timeline(self, samples, prime=False):
        L = lib()
        k = Key()
        L.e1002_key_init(ctypes.byref(k))
        if prime:
            L.e1002_key_prime_woken(ctypes.byref(k), 0)
        out = (ctypes.c_uint8 * 3)()
        events = []
        for t, pressed in samples:
            n = L.e1002_key_step(ctypes.byref(k), pressed, t, out)
            events += [(t, out[i]) for i in range(n)]
        return events

    def test_click(self):
        ev = self.run_timeline([(t, 1 if 10 <= t < 200 else 0) for t in range(0, 400, 10)])
        self.assertEqual(ev, [(40, 1), (230, 2), (230, 3)])      # down、（放開後去彈跳）up、click

    def test_long_press_sends_long_once_and_no_click(self):
        ev = self.run_timeline([(t, 1 if 10 <= t < 1500 else 0) for t in range(0, 1800, 10)])
        self.assertEqual([e for _, e in ev], [1, 4, 2])
        self.assertEqual(ev[1][0], 840)                          # down 在 40，按滿 800 ms 的那一步

    def test_bounce_shorter_than_the_debounce_time_makes_no_event(self):
        self.assertEqual(self.run_timeline([(0, 0), (10, 1), (20, 0), (30, 1), (40, 0), (200, 0)]), [])

    def test_the_key_that_woke_the_board_is_not_reported_again_when_released(self):
        ev = self.run_timeline([(t, 1 if t < 300 else 0) for t in range(0, 600, 10)], prime=True)
        self.assertEqual(ev, [])
        ev = self.run_timeline([(t, 1 if t < 300 or 400 <= t < 600 else 0) for t in range(0, 900, 10)], prime=True)
        self.assertEqual([e for _, e in ev], [1, 2, 3])          # 之後的第二次按壓照常報


class Pins(unittest.TestCase):
    def header(self):
        text = code(BOARD / "include" / "e1002_pins.h")
        return {m.group(1): int(m.group(2), 0) for m in re.finditer(r"#define E1002_PIN_(\w+)\s+(\d+)", text)}

    def test_pins_header_has_exactly_the_spec_table(self):
        self.assertEqual(self.header(), SPEC_PINS)

    def test_board_file_agrees_with_the_header_and_the_spec(self):
        p = toml_board()["pins"]
        h = SPEC_PINS
        got = {"SCK": p["epd"]["sck"], "MISO": p["epd"]["miso"], "MOSI": p["epd"]["mosi"], "EPD_CS": p["epd"]["cs"],
               "EPD_DC": p["epd"]["dc"], "EPD_RST": p["epd"]["rst"], "EPD_BUSY": p["epd"]["busy"],
               "SD_CS": p["sd"]["cs"], "SD_DET": p["sd"]["det"], "SD_EN": p["sd"]["en"],
               "KEY0": p["keys"]["key0"], "KEY1": p["keys"]["key1"], "KEY2": p["keys"]["key2"], "BOOT": p["keys"]["boot"],
               "LED": p["led"]["green"], "BUZZER": p["buzzer"]["pwm"], "VBAT_ADC": p["battery"]["adc"], "VBAT_EN": p["battery"]["en"],
               "I2C0_SDA": p["i2c0"]["sda"], "I2C0_SCL": p["i2c0"]["scl"], "I2C1_SDA": p["i2c1"]["sda"], "I2C1_SCL": p["i2c1"]["scl"],
               "UART0_TX": p["uart0"]["tx"], "UART0_RX": p["uart0"]["rx"]}
        self.assertEqual(got, h)

    def test_every_pin_line_in_the_board_file_cites_a_source_and_the_revision(self):
        text = TOML.read_text(encoding="utf-8")
        for tag in ("[SCH", "[GFX", "[ZEP", "[WIKI", "[實機]", "V1.2"):
            self.assertIn(tag, text, tag)
        for sec in ("epd", "sd", "keys", "led", "buzzer", "battery", "i2c0", "i2c1", "uart0"):
            block = re.search(r"(?ms)^\[pins\.%s\](.*?)(?=^\[|\Z)" % sec, text).group(0)
            self.assertRegex(block, r"\[(SCH|ZEP|GFX)", sec)

    def test_drivers_use_the_header_names_and_no_bare_pin_numbers(self):
        for f in ("ed2208.c", "board_keys.cpp", "board_sensors.cpp", "board_outputs.cpp", "board_power.cpp", "board_display.cpp"):
            src = code(BOARD / f)
            self.assertNotRegex(src, r"GPIO_NUM_\d+", f)
            self.assertNotRegex(src, r"gpio_set_level\(\s*\d", f)
            self.assertNotRegex(src, r"gpio_get_level\(\s*\d", f)

    def test_charger_is_on_i2c1_not_i2c0_and_the_i2c_buses_do_not_overlap(self):
        p = toml_board()["pins"]
        self.assertEqual((p["i2c1"]["sda"], p["i2c1"]["scl"]), (39, 40))
        self.assertEqual({p["i2c0"]["sda"], p["i2c0"]["scl"]} & {p["i2c1"]["sda"], p["i2c1"]["scl"]}, set())
        self.assertNotIn("6B", toml_board()["pins"]["i2c0"])

    def test_no_pin_is_used_twice_among_the_pins_the_firmware_drives(self):
        used = [v for k, v in SPEC_PINS.items() if k not in ("SCK", "MOSI", "MISO")]     # SCK／MOSI／MISO 本來就是 SPI2 共用
        self.assertEqual(len(used), len(set(used)))
        self.assertEqual(len(set(self.header().values())), len(self.header()))


class PanelDriver(unittest.TestCase):
    def setUp(self):
        self.src = code(BOARD / "ed2208.c")

    def test_init_sequence_is_seeed_gfx_byte_for_byte(self):
        body = re.search(r"ED2208_INIT_SEQ\[\]\s*=\s*\{(.*?)\};", self.src, re.S).group(1)
        nums = [int(x, 0) for x in re.findall(r"0x[0-9A-Fa-f]+|\b\d+\b", body)]
        seq, i = [], 0
        while i < len(nums):
            c, n = nums[i], nums[i + 1]
            seq.append((c, nums[i + 2:i + 2 + n]))
            self.assertEqual(len(nums[i + 2:i + 2 + n]), n, hex(c))
            i += 2 + n
        self.assertEqual(seq, GFX_INIT)

    def test_it_is_not_the_esphome_sequence(self):
        flat = re.sub(r"\s+", "", self.src)
        self.assertNotIn("0x06,4,0x6F,0x1F,0x17,0x49", flat)      # ESPHome／Seeed_GFX EPD_INIT 巨集的 BTST2
        self.assertNotIn("0x30,1,0x03", flat)                     # ESPHome 的 PLL
        self.assertNotIn("0x30,1,0x08", flat)

    def test_resolution_in_the_sequence_is_800x480(self):
        tres = dict(GFX_INIT)[0x61]
        self.assertEqual((tres[0] << 8 | tres[1], tres[2] << 8 | tres[3]), (800, 480))
        h = code(IDF / "components" / "e1002_board" / "ed2208.h")
        self.assertIn("#define ED2208_WIDTH 800", h)
        self.assertIn("#define ED2208_HEIGHT 480", h)
        self.assertIn("ED2208_PACKED_BYTES ((ED2208_WIDTH / 2) * ED2208_HEIGHT)", h)

    def test_busy_is_low_active_so_we_wait_for_high_and_the_pin_has_a_pull_up(self):
        wait = re.search(r"static uint32_t wait_idle\(.*?\n\}", self.src, re.S).group(0)
        self.assertRegex(wait, r"if \(gpio_get_level\(E1002_PIN_EPD_BUSY\)\)\s*\{\s*return ms;")     # 讀到高就離開
        self.assertNotRegex(wait, r"if \(!\s*gpio_get_level")
        self.assertRegex(self.src, r"in\.pull_up_en = GPIO_PULLUP_ENABLE")
        self.assertIn("#define BUSY_TIMEOUT_MS 5000", self.src)
        self.assertIn("#define REFRESH_TIMEOUT_MS 40000", self.src)

    def test_reset_pulse_and_step_order(self):
        self.assertRegex(self.src, r"#define RESET_LOW_MS 20\b")
        self.assertRegex(self.src, r"#define RESET_HIGH_MS 10\b")
        body = re.search(r"int ed2208_refresh\(.*", self.src, re.S).group(0)
        order = ["gpio_set_level(E1002_PIN_EPD_RST, 0)", "gpio_set_level(E1002_PIN_EPD_RST, 1)", "ED2208_INIT_SEQ[i]", "cmd(CMD_PON)",
                 "cmd(CMD_DTM)", "cmd(CMD_DRF)", "cmd(CMD_POF)", "cmd(CMD_DSLP)"]
        pos = [body.index(s) for s in order]
        self.assertEqual(pos, sorted(pos), "reset → 初始化 → PON → DTM → DRF → POF → DSLP")
        self.assertIn("#define CMD_DSLP 0x07", self.src)
        self.assertIn("#define DSLP_CHECK 0xA5", self.src)
        self.assertRegex(self.src, r"#define CMD_PON 0x04")
        self.assertRegex(self.src, r"#define CMD_DTM 0x10")
        self.assertRegex(self.src, r"#define CMD_DRF 0x12")
        self.assertRegex(self.src, r"#define CMD_POF 0x02")
        self.assertRegex(body, r"cmd\(CMD_DRF\) \|\| data1\(0x00\)")
        self.assertRegex(body, r"cmd\(CMD_POF\) \|\| data1\(0x00\)")
        self.assertRegex(body, r"cmd\(CMD_DSLP\) \|\| data1\(DSLP_CHECK\)")

    def test_picture_goes_out_in_internal_dma_chunks_not_straight_from_psram(self):
        self.assertIn("MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL", self.src)
        self.assertRegex(self.src, r"#define CHUNK 4000")
        self.assertNotRegex(self.src, r"spi_bytes\([^)]*fb")

    def test_spi_is_mode0_on_spi2_with_the_header_pins_and_manual_cs(self):
        self.assertRegex(self.src, r"#define SPI_HOST SPI2_HOST")
        self.assertRegex(self.src, r"dev\.mode = 0;")
        self.assertRegex(self.src, r"bus\.mosi_io_num = E1002_PIN_MOSI")
        self.assertRegex(self.src, r"bus\.sclk_io_num = E1002_PIN_SCK")
        self.assertRegex(self.src, r"dev\.spics_io_num = -1")


def gxepd2_set_partial_ram_area(x, y, w, h):
    """GxEPD2 GxEPD2_730c_GDEP073E01::_setPartialRamArea 的逐行翻譯（ZinggJM/GxEPD2 master，2026-11-23 讀過原始碼）：
        xe = x + w - 1;  ye = y + h;  // controller issue (one more)
        0x83, x/256, x%256, xe/256, xe%256, y/256, y%256, ye/256, ye%256, 0x01"""
    xe, ye = x + w - 1, y + h
    return bytes([x // 256, x % 256, xe // 256, xe % 256, y // 256, y % 256, ye // 256, ye % 256, 0x01])


class PartialWindow(unittest.TestCase):
    """局部刷新的視窗（0x83）：對齊、參數位元組、視窗內的打包。出處見 SOURCE.md「局部刷新」。"""

    def align(self, x, y, w, h):
        out = Rect()
        rc = lib().e1002_align_window(x, y, w, h, ctypes.byref(out))
        return None if rc != 0 else (out.x, out.y, out.w, out.h)

    def test_x_is_widened_to_multiples_of_8_and_y_is_left_alone(self):
        self.assertEqual(self.align(10, 20, 30, 40), (8, 20, 32, 40))          # 10..40 → 8..40
        self.assertEqual(self.align(8, 20, 32, 40), (8, 20, 32, 40))           # 已經對齊就不動
        self.assertEqual(self.align(9, 21, 1, 1), (8, 21, 8, 1))
        self.assertEqual(self.align(0, 0, 800, 480), (0, 0, 800, 480))
        self.assertEqual(self.align(795, 10, 3, 3), (792, 10, 8, 3))            # 右緣在面板邊上
        self.assertEqual(self.align(788, 2, 10, 10), (784, 2, 16, 10))          # 離線標記

    def test_the_window_is_clamped_to_the_panel_and_an_empty_or_outside_one_is_refused(self):
        self.assertEqual(self.align(-5, -5, 20, 20), (0, 0, 16, 15))
        self.assertEqual(self.align(790, 470, 100, 100), (784, 470, 16, 10))
        for bad in ((0, 0, 0, 5), (0, 0, 5, 0), (800, 0, 5, 5), (0, 480, 5, 5), (-20, 0, 10, 5)):
            self.assertIsNone(self.align(*bad), bad)

    def test_every_aligned_window_has_an_even_byte_width_and_stays_inside_the_panel(self):
        for x in range(0, 800, 37):
            for w in (1, 2, 3, 7, 8, 9, 100, 800 - x):
                r = self.align(x, 3, w, 7)
                if r is None:
                    continue
                self.assertEqual((r[0] % 8, r[2] % 8), (0, 0), (x, w))
                self.assertLessEqual(r[0], x)
                self.assertGreaterEqual(r[0] + r[2], min(x + w, 800))
                self.assertLessEqual(r[0] + r[2], 800)

    def params(self, r):
        out = ctypes.create_string_buffer(9)
        lib().e1002_window_params(ctypes.byref(Rect(*r)), out)
        return out.raw

    def test_0x83_parameters_match_gxepd2_byte_for_byte_including_the_one_extra_in_ye(self):
        self.assertEqual(self.params((8, 20, 32, 40)), bytes([0x00, 0x08, 0x00, 0x27, 0x00, 0x14, 0x00, 0x3C, 0x01]))     # xe＝8+32-1＝39、ye＝20+40＝60
        self.assertEqual(self.params((0, 0, 800, 480)), bytes([0x00, 0x00, 0x03, 0x1F, 0x00, 0x00, 0x01, 0xE0, 0x01]))   # xe＝799＝0x031F、ye＝480＝0x01E0
        self.assertEqual(self.params((784, 2, 16, 10)), bytes([0x03, 0x10, 0x03, 0x1F, 0x00, 0x02, 0x00, 0x0C, 0x01]))
        for r in ((0, 0, 8, 1), (8, 100, 400, 300), (792, 479, 8, 1), (256, 256, 256, 224)):
            self.assertEqual(self.params(r), gxepd2_set_partial_ram_area(*r), r)

    def test_the_window_stream_is_the_rows_of_the_window_two_pixels_a_byte_left_in_the_high_nibble(self):
        L = lib()
        palette = ["white", "black", "red", "yellow", "green", "blue"]
        bad, m = build_map(L, palette)
        self.assertEqual(bad, 0)
        mp = bytes(m)
        w, h = 800, 480
        fb = bytes(((x * 7 + y * 13) % 6) for y in range(h) for x in range(w))
        r = Rect(8, 20, 32, 5)
        total = (r.w // 2) * r.h
        want = bytearray()
        for y in range(r.y, r.y + r.h):
            for x in range(r.x, r.x + r.w, 2):
                want.append(mp[fb[y * w + x]] << 4 | mp[fb[y * w + x + 1]])
        self.assertEqual(len(want), total)
        got = bytearray()
        off = 0
        while True:                                                   # 驅動一塊一塊要（CHUNK 4000）；這裡用不整除的 7 個 byte 逼出邊界
            buf = ctypes.create_string_buffer(7)
            n = L.e1002_pack_window(fb, w, ctypes.byref(r), mp, off, buf, 7)
            if n == 0:
                break
            got += buf.raw[:n]
            off += n
        self.assertEqual(bytes(got), bytes(want))
        # 整頁的視窗＝和整頁打包同一串（局部與整頁走同一個打包規則）
        full = Rect(0, 0, 800, 480)
        buf = ctypes.create_string_buffer(192000)
        self.assertEqual(L.e1002_pack_window(fb, w, ctypes.byref(full), mp, 0, buf, 192000), 192000)
        ref = ctypes.create_string_buffer(192000)
        L.e1002_pack_pixels(fb, 384000, mp, ref)
        self.assertEqual(buf.raw, ref.raw)


class PartialDriver(unittest.TestCase):
    """ed2208.c 的局部刷新流程（沒有硬體，守衛原始碼；真機沒驗）：順序與 GxEPD2 refresh(x,y,w,h) 一致，而且整頁路徑一個 byte 都沒變。"""

    def setUp(self):
        self.src = code(BOARD / "ed2208.c")
        self.impl = re.search(r"static int refresh_impl\(ed2208_fill_fn fill, void \*ctx, const e1002_rect \*win, ed2208_stats \*st\)\s*\{.*", self.src, re.S).group(0)

    def test_the_window_command_and_the_cdi_value_are_the_gxepd2_ones(self):
        self.assertIn("#define CMD_WINDOW 0x83", self.src)
        self.assertIn("#define CMD_CDI 0x50", self.src)
        self.assertIn("#define CDI_PARTIAL 0xFF", self.src)
        self.assertIn("e1002_window_params(win, wp)", self.impl)

    def test_partial_order_is_pon_window_dtm_window_cdi_drf(self):
        marks = ["cmd(CMD_PON)", "rc = set_window(wp);", "cmd(CMD_DTM)", "rc = set_window(wp) || cmd(CMD_CDI) || data1(CDI_PARTIAL)", "cmd(CMD_DRF)",
                 "cmd(CMD_POF)", "cmd(CMD_DSLP)"]
        pos = [self.impl.index(m) for m in marks]
        self.assertEqual(pos, sorted(pos))

    def test_both_window_commands_and_the_cdi_change_exist_only_on_the_partial_path(self):
        for m in ("rc = set_window(wp);", "rc = set_window(wp) || cmd(CMD_CDI) || data1(CDI_PARTIAL)"):
            at = self.impl.index(m)
            self.assertIn("win != NULL", self.impl[max(0, at - 40):at], m)
        self.assertEqual(self.impl.count("set_window("), 2)
        self.assertEqual(self.src.count("CDI_PARTIAL"), 2)                   # 定義＋這一處使用
        # 整頁的入口照舊：視窗是 NULL
        self.assertRegex(self.src, r"int ed2208_refresh\(ed2208_fill_fn fill, void \*ctx, ed2208_stats \*st\) \{ return refresh_impl\(fill, ctx, NULL, st\); \}")

    def test_the_stream_length_is_the_windows_and_a_short_stream_is_an_error(self):
        self.assertIn("total = (size_t)(win->w / 2) * (size_t)win->h;", self.impl)
        self.assertIn("off != total", self.impl)

    def test_the_board_aligns_the_window_and_refuses_one_outside_the_panel(self):
        c = code(BOARD / "board_display.cpp")
        self.assertIn("e1002_align_window(info->x, info->y, info->w, info->h, &src.win)", c)
        self.assertRegex(c, r"e1002_align_window\([^)]*\) != 0\) \{[^}]*return -1;")
        self.assertIn("ed2208_refresh_window(fill, ctx, win, &st)", c)

    def test_source_md_records_which_source_has_the_window_command_and_which_do_not(self):
        t = (BOARD / "SOURCE.md").read_text(encoding="utf-8")
        for needle in ("局部刷新", "0x83", "GxEPD2", "GxEPD2_730c_GDEP073E01.cpp", "_setPartialRamArea", "EPD_SET_WINDOW", "Partial updates not supported", "沒在真機驗過"):
            self.assertIn(needle, t, needle)


class DisplayEvidence(unittest.TestCase):
    """驅動回報成功不算證據（board-bringup 鐵則 5）：每次刷新都量 BUSY 等了多久、印出來。"""

    def setUp(self):
        self.src = Path(BOARD / "board_display.cpp").read_text(encoding="utf-8")

    def test_every_refresh_logs_count_and_busy_time(self):
        self.assertRegex(self.src, r'"epd refresh mode=%s rect=%d,%d,%d,%d debt=%u busy_ms=%u')
        self.assertRegex(self.src, r"drf_ms=%u")
        self.assertRegex(self.src, r'win == nullptr \? "full" : "partial"')
        self.assertIn("RTC_DATA_ATTR uint32_t g_refresh_n", self.src)
        self.assertIn("++g_refresh_n", self.src)

    def test_a_refresh_that_returns_too_fast_is_called_out(self):
        self.assertRegex(self.src, r"st\.drf_ms < 1000")
        self.assertIn("BUSY returned after only", self.src)

    def test_a_palette_color_without_a_panel_index_is_refused_not_whitewashed(self):
        c = code(BOARD / "board_display.cpp")
        self.assertIn("e1002_build_map(palette, palette_count, src.map)", c)
        self.assertRegex(c, r"if \(bad != 0\) \{[^}]*return -1;")

    def test_only_800x480_is_accepted(self):
        c = code(BOARD / "board_display.cpp")
        self.assertRegex(c, r"width != ED2208_WIDTH \|\| height != ED2208_HEIGHT")


class FirmwareMain(unittest.TestCase):
    def setUp(self):
        self.app = code(IDF / "main" / "app_main.cpp")

    def test_sleep_wakes_on_the_timer_and_any_of_the_three_keys_going_low(self):
        body = re.search(r"void p_sleep\(.*?\n\}", self.app, re.S).group(0)
        self.assertIn("esp_sleep_enable_timer_wakeup", body)
        self.assertRegex(body, r"esp_sleep_enable_ext1_wakeup_io\(keys, ESP_EXT1_WAKEUP_ANY_LOW\)")
        self.assertIn("board::keys_arm_wake()", body)
        self.assertLess(body.index("power_hold_through_sleep"), body.index("esp_deep_sleep_start"))
        keys = code(BOARD / "board_keys.cpp")
        arm = re.search(r"uint64_t keys_arm_wake\(\) \{.*?\n\}", keys, re.S).group(0)
        self.assertIn("rtc_gpio_pullup_en", arm)
        self.assertIn("mask |= 1ULL << kPins[i]", arm)
        self.assertRegex(keys, r"constexpr gpio_num_t kPins\[kKeyCount\] = \{static_cast<gpio_num_t>\(E1002_PIN_KEY0\)")

    def test_framebuffer_is_in_psram_with_room_for_the_save_buffer(self):
        self.assertIn("MALLOC_CAP_SPIRAM", self.app)
        self.assertIn("node_fb_needed(&EDGEWEAVE_BOARD)", self.app)
        self.assertNotRegex(self.app, r"uint8_t g_fb\[")                 # 不在 DRAM 裡

    def test_test_card_only_on_a_cold_boot_and_can_be_compiled_out(self):
        self.assertRegex(self.app, r"#if CONFIG_E1002_BOOT_TESTCARD\s+.*?if \(S\.wake == NODE_WAKE_FIRST_BOOT\) \{\s*board::display_testcard\(\);", )
        kc = (IDF / "main" / "Kconfig.projbuild").read_text(encoding="utf-8")
        self.assertRegex(kc, r"config E1002_BOOT_TESTCARD\s+bool .*\s+default y")

    def test_it_registers_the_three_keys_led_and_tone_but_no_usb_wired_standby(self):
        for h in ("plat.poll_key = p_key", "plat.wake_key = p_wake_key", "plat.led_set = p_led", "plat.tone_play = p_tone",
                  "plat.display_present_ex = p_present_ex", "ew_compat_attach(&plat)"):
            self.assertIn(h, self.app)
        self.assertNotIn("usb_serial_jtag", self.app)               # USB 是 CH340，沒有 USB Serial/JTAG
        self.assertNotIn("plat.wired_present", self.app)
        self.assertNotIn("plat.wired_wait", self.app)
        self.assertNotIn("plat.poll_button", self.app)

    def test_the_board_layer_does_not_touch_ota_molt_or_the_log_hook(self):
        for p in sorted(IDF.rglob("*")):
            if p.is_file() and p.suffix in (".c", ".cpp", ".h", ".hpp") and p.name != "app_main.cpp":
                t = code(p)
                for bad in ("esp_ota_", "ota::", "molt", "remote_log", "plat.ota_", "plat.log_tail"):
                    self.assertNotIn(bad, t, "%s: %s" % (p.name, bad))
        app = self.app
        for bad in ("esp_ota_", "ota::", "remote_log::", "plat.ota_", "plat.log_tail"):
            self.assertNotIn(bad, app, bad)
        self.assertLess(app.index("ew_compat_init();"), app.index("board::power_init();"))       # 先於任何 log

    def test_console_is_the_ch340_uart_and_flash_psram_match_the_measured_chip(self):
        d = (IDF / "sdkconfig.defaults").read_text(encoding="utf-8")
        self.assertIn("CONFIG_ESP_CONSOLE_UART_DEFAULT=y", d)
        self.assertNotIn("CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y", d)
        self.assertIn("CONFIG_ESP_CONSOLE_SECONDARY_NONE=y", d)       # 備用 console 也不走 USB Serial/JTAG：GPIO19／20 是 I2C0
        self.assertIn("CONFIG_ESPTOOLPY_FLASHSIZE_32MB=y", d)
        self.assertIn("CONFIG_ESPTOOLPY_FLASHMODE_QIO=y", d)
        self.assertIn("CONFIG_SPIRAM=y", d)
        self.assertIn("CONFIG_SPIRAM_MODE_OCT=y", d)
        self.assertIn("CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y", d)


class Partitions(unittest.TestCase):
    def rows(self):
        out = {}
        for l in (IDF / "partitions.csv").read_text().splitlines():
            if l.strip() and not l.startswith("#"):
                f = [x.strip() for x in l.rstrip(",").split(",")]
                out[f[0]] = (f[1], f[2], int(f[3], 0), int(f[4], 0))
        return out

    def test_32mb_layout_keeps_the_rescue_path_and_equal_app_slots(self):
        r = self.rows()
        self.assertEqual(r["nvs"][2:], (0x9000, 0x6000))
        self.assertEqual(r["phy_init"][2:], (0xf000, 0x1000))
        self.assertEqual(r["otadata"][2:], (0x10000, 0x2000))
        self.assertEqual(r["factory"][1:3], ("factory", 0x20000))
        self.assertEqual(r["factory"][3], r["ota_0"][3])
        self.assertEqual(r["ota_0"][3], r["ota_1"][3])
        self.assertGreaterEqual(r["factory"][3], 0x300000)

    def test_nothing_overlaps_and_it_all_fits_in_32mb(self):
        spans = sorted((v[2], v[2] + v[3], k) for k, v in self.rows().items())
        for (a0, a1, an), (b0, b1, bn) in zip(spans, spans[1:]):
            self.assertLessEqual(a1, b0, "%s 和 %s 重疊" % (an, bn))
        self.assertLessEqual(spans[-1][1], 0x2000000)

    def test_fbstore_holds_five_slots_of_a_full_800x480_picture(self):
        fb = self.rows()["fbstore"]
        self.assertEqual(fb[:2], ("data", "0x40"))
        slot = (fb[3] // 5) & ~0xFFF                                   # ew_fbstore 的算法：分區 ÷ 5，捨去到 4KB
        self.assertGreaterEqual(slot, 800 * 480 * 4 // 8 + 16)        # 192,000 bytes 的 4 bit 畫面＋16 bytes 標頭
        self.assertEqual(slot, 0x2F000)

    def test_fbstore_slot_rule_gives_epd154g_its_old_12kb_slots(self):
        text = (ROOT / "firmware" / "idf" / "epd154g" / "partitions.csv").read_text()
        row = [l for l in text.splitlines() if l.startswith("fbstore")][0]
        size = int([x.strip() for x in row.rstrip(",").split(",")][4], 0)
        self.assertEqual((size // 5) & ~0xFFF, 0x3000)                 # 舊的 SLOT_BYTES：換成共用元件之後版面不變

    def test_the_build_files_point_at_the_same_project_name_the_cli_publishes(self):
        text = (IDF / "CMakeLists.txt").read_text()
        self.assertRegex(text, r"(?m)^project\(edgeweave_e1002\)")
        self.assertIn("ew_fbstore", text)


class BoardDeclaration(unittest.TestCase):
    def test_declared_capabilities_match_what_the_spec_asks_for(self):
        b = toml_board()
        caps = {c["id"]: c for c in b["capability"]}
        self.assertEqual((b["chip"], b["flash_mb"], b["psram_mb"]), ("esp32s3", 32, 8))
        s = caps["screen"]["spec"]
        self.assertEqual((s["width"], s["height"], s["refresh"], s["sleepy"]), (800, 480, "slow", True))
        self.assertEqual(sorted(s["palette"]), ["black", "blue", "green", "red", "white", "yellow"])
        self.assertEqual(sorted(k for k in caps if caps[k]["kind"] == "input.button"), ["key0", "key1", "key2"])
        self.assertEqual(sorted(c["kind"] for c in b["capability"] if c["kind"].startswith(("sense.", "actuator.", "audio.", "sys.", "node."))),
                         ["actuator.led", "audio.tone", "node.sleep", "sense.battery", "sense.humidity", "sense.temperature", "sys.firmware", "sys.log"])
        self.assertEqual(caps["sleep"]["spec"], {"deep": True})
        self.assertEqual(caps["led"]["spec"]["colors"], ["green"])

    def test_partial_and_full_refresh_alternate_in_the_board_description(self):
        """2026-11-23 owner：局部和整頁交替（局部會漸層偏藍，所以局部過的格子再變就整頁）；局部之後沒變也整頁洗一次（partial_clean，通用選項）。"""
        s = next(c["spec"] for c in toml_board()["capability"] if c["kind"] == "display.scene")
        self.assertEqual((s["ghost_hard"], s["ghost_low"]), (1, 1))
        self.assertIs(s["partial_clean"], True)
        text = TOML.read_text(encoding="utf-8")
        self.assertRegex(text, r"ghost_low\s*=\s*1[^\n]*交替[^\n]*2026-11-23")                  # 註解寫明決定與日期
        self.assertRegex(text, r"ghost_hard\s*=\s*1[^\n]*偏藍")                           # 原因：局部會偏藍
        self.assertRegex(text, r"partial_clean\s*=\s*true[^\n]*整頁")
        import sys
        sys.path.insert(0, str(ROOT))
        from firmware.tools import gen_board
        self.assertRegex(gen_board.generate("seeed-reterminal-e1002"), r"\n\s*0,\n\s*1,\n\s*1,\n\s*1,\n\s*0,\n\s*0\n\};", "生成的板子描述最後六欄是 emissive（0）、ghost_low、ghost_hard、partial_clean，加上沒宣告所以是 0 的 partial_area_pct、clean_fast")

    def test_partial_clean_is_a_generic_board_option_not_an_e1002_special_case(self):
        """沒宣告 partial_clean 的板子產生 0；node_core 與模擬節點只認這個欄位，不認板子名字。"""
        import sys
        sys.path.insert(0, str(ROOT))
        from firmware.tools import gen_board
        self.assertRegex(gen_board.generate("waveshare-esp32-s3-epaper-1.54g"), r"\n\s*0\n\};")
        for f in ("firmware/node_core/node_refresh.c", "firmware/node_core/node_refresh.h", "sim/refresh.py", "sim/node.py"):
            self.assertNotIn("e1002", (ROOT / f).read_text(encoding="utf-8").lower(), f)

    def test_the_firmware_header_can_be_generated_from_it(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from firmware.tools import gen_board
        text = gen_board.generate("seeed-reterminal-e1002")
        self.assertIn("#define EDGEWEAVE_FB_BYTES 384000", text)
        self.assertEqual(text.count('"input.button"'), 3)
        self.assertIn('"actuator.led"', text)
        self.assertIn('"audio.tone"', text)

    def test_image_and_panel_colors_are_declared_as_the_coordinator_asked(self):
        s = next(c["spec"] for c in toml_board()["capability"] if c["kind"] == "display.scene")
        self.assertEqual(s["max_image_bytes"], 192000)                       # 800×480 × 4 bpp
        self.assertGreaterEqual(s["max_elements"], 120)
        rgb = {k: tuple(int(v[i:i + 2], 16) for i in (1, 3, 5)) for k, v in s["panel_rgb"].items()}
        self.assertEqual(rgb, {"black": (0, 0, 0), "white": (245, 245, 240), "yellow": (230, 200, 40),    # Zephyr dts color-palette
                               "red": (196, 50, 58), "blue": (40, 85, 180), "green": (60, 140, 75)})
        self.assertEqual(sorted(s["panel_rgb"]), sorted(s["palette"]))


def limits():
    text = code(IDF / "node_limits.h")
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"#define (NODE_\w+)\s+(\d+)", text)}


class NodeCapacity(unittest.TestCase):
    """E1002 的節點核心容量：一則 show 帶整張 192,000 bytes 的圖、snapshot 回讀 384,000 bytes，預設的 16 KB／131,072 不夠。
    容量由板子自己的標頭覆寫（node_limits.h），Linux 版與 ESP-IDF 專案帶同一個檔案；其他板子的預設值不動。"""

    def spec(self):
        return next(c["spec"] for c in toml_board()["capability"] if c["kind"] == "display.scene")

    def test_the_receive_buffer_holds_a_full_image_show_and_the_framebuffer_holds_a_snapshot(self):
        L, s = limits(), self.spec()
        self.assertGreaterEqual(L["NODE_RPC_MAX"], s["max_image_bytes"] + s["max_elements"] * 100)   # 圖＋最多 120 個元素（每個保守算 100 bytes）
        self.assertGreaterEqual(L["NODE_RPC_MAX"], 192000 + 4096)
        self.assertGreaterEqual(L["NODE_FB_MAX"], 800 * 480)                                          # snapshot 回讀 384,000 bytes
        self.assertGreaterEqual(L["NODE_MAX_ELEMENTS"], s["max_elements"])
        self.assertGreaterEqual(L["NODE_POOL_BYTES"], 2048)
        self.assertLess(s["max_mask_bytes"] + s["max_elements"] * 100, L["NODE_RPC_MAX"])

    def test_the_defaults_for_every_other_board_are_unchanged_and_only_overridable(self):
        h = (ROOT / "firmware" / "node_core" / "node_core.h").read_text(encoding="utf-8")
        for name, default in (("NODE_MAX_ELEMENTS", 64), ("NODE_POOL_BYTES", 2048), ("NODE_RPC_MAX", 16384), ("NODE_FB_MAX", 131072)):
            self.assertRegex(h, r"#ifndef %s\s+#define %s %d\b" % (name, name, default))

    def test_the_host_build_and_the_firmware_take_the_same_limits_file(self):
        mk = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("E1002_LIMITS = firmware/idf/e1002/node_limits.h", mk)
        host = re.search(r"build/fw/edgeweave-node-host-e1002:.*?\n\t@mkdir.*?\n\t\$\(CC\)[^\n]*", mk, re.S).group(0)
        self.assertIn("-include $(E1002_LIMITS)", host)
        cm = (IDF / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertRegex(cm, r'idf_build_set_property\(COMPILE_OPTIONS "-include\$\{CMAKE_CURRENT_LIST_DIR\}/node_limits\.h" APPEND\)')
        self.assertLess(cm.index("idf_build_set_property(COMPILE_OPTIONS"), cm.index("project(edgeweave_e1002)"))     # project() 之前才會套到每個元件

    def test_the_node_and_the_framebuffer_live_in_psram(self):
        app = code(IDF / "main" / "app_main.cpp")
        self.assertRegex(app, r"g_node = static_cast<node \*>\(heap_caps_calloc\(1, sizeof\(node\), MALLOC_CAP_SPIRAM\)\)")
        self.assertRegex(app, r"g_fb = static_cast<uint8_t \*>\(heap_caps_malloc\(node_fb_needed\(&EDGEWEAVE_BOARD\), MALLOC_CAP_SPIRAM\)\)")
        self.assertNotRegex(app, r"\bnode g_node\b")                                                  # 256 KiB 的結構不在 DRAM 裡
        self.assertIn("node_init(g_node,", app)
        self.assertIn("CONFIG_SPIRAM=y", (IDF / "sdkconfig.defaults").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
