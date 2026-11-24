"""Metalio E-Ink 4 的板子層守衛（SPEC-METALIO §2、計畫 2026-11-23-metalio-wave1.md）。

韌體在主機上跑不了，所以：
- 板子資料（boards/metalio-e-ink4.toml）的腳位、位址、虛擬鍵座標、能力清單用「再打一次」的原文核對（SPEC_PINS 等），
  有人把腳位改錯、拿掉出處、換掉能力，這裡會失敗；
- 純函式（旋轉、觸控分類、電量）編成 build/libmetalio_logic.so 用 ctypes 驗（Task 2）；
- 初始化序列、開機順序、分區表、周邊缺席時不當機等用原始碼釘住（Task 2）。
"""
import ctypes
import hashlib
import random
import re
import tomllib
import unittest
from pathlib import Path

from tests.support import ROOT, build

TOML = ROOT / "boards" / "metalio-e-ink4.toml"
IDF = ROOT / "firmware" / "idf" / "metalio"
BOARD = IDF / "components" / "metalio_board"
PINS_H = BOARD / "include" / "metalio_pins.h"

# SPEC-METALIO §2（[CZ] config.h、README §7）的腳位表，在這裡獨立再打一次。
SPEC_PINS = {
    "EPD_MOSI": 8, "EPD_SCLK": 14, "EPD_CS": 45, "EPD_DC": 13, "EPD_RST": 18, "EPD_BUSY": 9,
    "I2C_SDA": 41, "I2C_SCL": 42, "TOUCH_INT": 1, "EXP_INT": 2,
    "SD_CLK": 38, "SD_CMD": 40, "SD_D0": 39, "SD_DAT3": 46,
    "BOOT": 0, "POWER": 3, "VIBE": 44,
    "MODEM_TX": 12, "MODEM_RX": 11, "MODEM_MRDY": 21, "MODEM_SRDY": 5,
}
EXPANDER = {"USB_MUX_SEL": "p0_0", "PA_SWITCH": "p0_1", "PA": "p0_4", "SCREEN_SOCKET_PWR": "p0_5",
            "MAIN_PWR": "p0_6", "VOL_DOWN": "p0_7", "VOL_UP": "p1_0", "TOUCH_RST": "p1_1",
            "PWR_KEY_PULSE": "p1_3", "ACCEL_INT": "p1_4"}
I2C_ADDR = {"tca9555": 0x20, "cst816s": 0x15, "pcf8563": 0x51, "bq27220": 0x55, "cx25601n": 0x6B, "sc7a20h": 0x19}
# 腳名 → toml 裡的位置（段、鍵）
PIN_PATH = {
    "EPD_MOSI": ("epd", "mosi"), "EPD_SCLK": ("epd", "sclk"), "EPD_CS": ("epd", "cs"), "EPD_DC": ("epd", "dc"),
    "EPD_RST": ("epd", "rst"), "EPD_BUSY": ("epd", "busy"),
    "I2C_SDA": ("i2c", "sda"), "I2C_SCL": ("i2c", "scl"), "TOUCH_INT": ("touch", "int"), "EXP_INT": ("expander", "int_gpio"),
    "SD_CLK": ("sd", "clk"), "SD_CMD": ("sd", "cmd"), "SD_D0": ("sd", "d0"), "SD_DAT3": ("sd", "dat3"),
    "BOOT": ("misc", "boot"), "POWER": ("misc", "power"), "VIBE": ("misc", "vibe"),
    "MODEM_TX": ("modem", "tx"), "MODEM_RX": ("modem", "rx"), "MODEM_MRDY": ("modem", "mrdy"), "MODEM_SRDY": ("modem", "srdy"),
}
EXPANDER_KEY = {"USB_MUX_SEL": "usb_mux_sel", "PA_SWITCH": "pa_switch", "PA": "pa", "SCREEN_SOCKET_PWR": "screen_socket_pwr",
                "MAIN_PWR": "main_pwr", "VOL_DOWN": "vol_down", "VOL_UP": "vol_up", "TOUCH_RST": "touch_rst",
                "PWR_KEY_PULSE": "pwr_key_pulse", "ACCEL_INT": "accel_int"}


def toml_board():
    return tomllib.loads(TOML.read_text(encoding="utf-8"))


class BoardData(unittest.TestCase):
    def test_every_pin_equals_the_spec_table(self):
        b = toml_board()
        for name, gpio in SPEC_PINS.items():
            sec, key = PIN_PATH[name]
            with self.subTest(pin=name):
                self.assertEqual(b["pins"][sec][key], gpio)

    def test_the_expander_pins_use_the_p_port_bit_names(self):
        b = toml_board()
        for name, want in EXPANDER.items():
            with self.subTest(pin=name):
                self.assertEqual(b["pins"]["expander"][EXPANDER_KEY[name]], want)
        self.assertEqual(len(EXPANDER), len(EXPANDER_KEY))

    def test_i2c_addresses(self):
        self.assertEqual(toml_board()["pins"]["i2c"]["addr"], I2C_ADDR)

    def test_virtual_keys_are_outside_the_panel_at_y_900(self):
        v = toml_board()["pins"]["vkeys"]
        self.assertEqual((v["y"], v["left_x"], v["middle_x"], v["right_x"]), (900, 80, 400, 240))

    def test_every_pin_key_names_its_source_in_an_inline_comment(self):
        """每個 [pins.*] 的鍵都要在同一行的註解寫出處（[CZ …] 或 [DEV …]）：沒有出處的腳位等於沒有。"""
        section = None
        seen = 0
        for n, line in enumerate(TOML.read_text(encoding="utf-8").splitlines(), 1):
            m = re.match(r"\s*\[([^\]]+)\]\s*(#.*)?$", line)
            if m and not line.lstrip().startswith("[["):
                section = m.group(1)
                continue
            if line.lstrip().startswith("[["):
                section = None
                continue
            k = re.match(r"\s*([A-Za-z0-9_]+)\s*=\s*(.*)$", line)
            if section is None or not section.startswith("pins.") or not k:
                continue
            seen += 1
            comment = k.group(2).split("#", 1)[1] if "#" in k.group(2) else ""
            self.assertTrue("[CZ" in comment or "[DEV" in comment, "第 %d 行 %s.%s 沒有出處註解（[CZ …]／[DEV …]）" % (n, section, k.group(1)))
        self.assertGreater(seen, 40)

    def test_capabilities_match_the_interfaces_of_the_plan(self):
        caps = {c["id"]: c for c in toml_board()["capability"]}
        self.assertEqual(
            [(c["id"], c["kind"]) for c in toml_board()["capability"]],
            [("screen", "display.scene"), ("touch", "input.touch"),
             ("prev", "input.button"), ("next", "input.button"),     # 左鍵（HOME）不宣告：永遠屬於系統層（T7）
             ("vol_up", "input.button"), ("vol_down", "input.button"), ("side", "input.button"),
             ("battery", "sense.battery"), ("sleep", "node.sleep"), ("fw", "sys.firmware"), ("log", "sys.log"), ("clock", "sys.clock"),
             ("widget", "ui.widget")])
        s = caps["screen"]["spec"]
        self.assertEqual((s["width"], s["height"]), (480, 800))
        self.assertEqual(s["palette"], ["white", "black"])
        self.assertIs(s["sleepy"], False)
        self.assertGreater(s["ghost_hard"], 0)
        self.assertEqual((caps["touch"]["spec"]["width"], caps["touch"]["spec"]["height"]), (480, 800))
        self.assertNotIn("power", caps)                                  # POWER 是系統保留，不宣告成按鍵

    def test_the_board_is_a_complete_board_for_the_simulator_and_the_firmware_generator(self):
        from sim.node import SimNode
        n = SimNode(str(TOML), "x", "t")
        self.assertTrue(n.caps)


# ---------------------------------------------------------------------------------------------------------------------------------------
# Task 2：板子層

# [CZ] esp_lcd_panel_ssd1677.c 的 epaper_panel_init（SSD1677_EPD_OPT_PATH＝0，booster 檔位 2），逐條再打一次（SWRST 之後到載入 LUT 之前）。
EPD_INIT = [
    (0x12, [], 10),                                                    # SWRST，之後 vTaskDelay(10 ms)
    (0x18, [0x80], 0),                                                 # TEMP_SENSOR_CTRL：內部溫度感測
    (0x37, [0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x00, 0x00, 0x00, 0x00], 0),   # PING_PONG
    (0x0C, [0xAE, 0xC7, 0xC3, 0xC0, 0x80], 0),                         # BOOSTER_SOFT_START A..E
    (0x01, [0xDF, 0x01, 0x02], 0),                                     # DRIVER_OUTPUT_CTRL：(480-1)&0xFF、(480-1)>>8、0x02
    (0x3C, [0x01], 0),                                                 # SET_BORDER_WAVEFORM
]
# 原廠檔案的 sha256（2026-11-23 從 d12f481 取得）：LUT 標頭一個位元組都不能改
LUT_SHA256 = {
    "epd_lut_fastupdate.h": "610ccd19efeaa29201e6787a4363a345fd3e0b49c034769613e5080a213e6f37",
    "epd_lut_partial.h": "66faab4e3265651ec183eadc758e29f6a0bf5b89bf555f2e758f9c9581454f4b",
    "epd_lut_4gray.h": "d29906051ad08844062af0e96ed6310c0c3d3ce06484741a3346403e172988ec",
}
# 啟用中的那份 LUT（#if 1）的 [105]→GATE、[106..108]→SOURCE、[109]→VCOM
LUT_TAIL = {"epd_lut_fastupdate.h": (0x17, [0x41, 0xBA, 0x32], 0x50), "epd_lut_partial.h": (0x17, [0x41, 0xBA, 0x32], 0x00)}

PART_TABLE = [
    ("nvs", "data", "nvs", 0x9000, 0x6000),
    ("phy_init", "data", "phy", 0xf000, 0x1000),
    ("otadata", "data", "ota", 0x10000, 0x2000),
    ("factory", "app", "factory", 0x20000, 0x300000),
    ("ota_0", "app", "ota_0", 0x320000, 0x380000),
    ("ota_1", "app", "ota_1", 0x6A0000, 0x380000),
    ("fbstore", "data", "0x40", 0xA20000, 0x78000),
    ("sys", "data", "fat", 0xA98000, 0x548000),
    ("coredump", "data", "coredump", 0xFF0000, 0x10000),
]


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def code(path):
    return strip_comments(Path(path).read_text(encoding="utf-8"))


class Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int)]


class PRect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("w", ctypes.c_int), ("h", ctypes.c_int)]

    def tup(self):
        return (self.x, self.y, self.w, self.h)


class EpdStep(ctypes.Structure):
    _fields_ = [("cmd", ctypes.c_uint8), ("n", ctypes.c_uint8), ("params", ctypes.c_uint8 * 16), ("delay_ms", ctypes.c_uint16)]


class LutRegs(ctypes.Structure):
    _fields_ = [("vcom", ctypes.c_uint8), ("gate", ctypes.c_uint8), ("source", ctypes.c_uint8 * 3)]


class Key(ctypes.Structure):
    _fields_ = [("stable", ctypes.c_uint8), ("cand", ctypes.c_uint8), ("long_sent", ctypes.c_uint8), ("cand_ms", ctypes.c_uint32), ("down_ms", ctypes.c_uint32)]


class TsEvent(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_int), ("x", ctypes.c_int), ("y", ctypes.c_int)]


class Ts(ctypes.Structure):
    _fields_ = [("active", ctypes.c_int), ("x", ctypes.c_int), ("y", ctypes.c_int), ("down_x", ctypes.c_int), ("down_y", ctypes.c_int),
                ("down_ms", ctypes.c_uint32), ("last_contact_ms", ctypes.c_uint32), ("max_d2", ctypes.c_int), ("sent_x", ctypes.c_int),
                ("sent_y", ctypes.c_int), ("sent_ms", ctypes.c_uint32), ("tap_pending", ctypes.c_int), ("tap_x", ctypes.c_int), ("tap_y", ctypes.c_int)]


class Recharge(ctypes.Structure):
    _fields_ = [("fails", ctypes.c_uint), ("backoff", ctypes.c_int), ("resume_ms", ctypes.c_uint32)]


class Usb(ctypes.Structure):
    _fields_ = [("seen", ctypes.c_int), ("last_ms", ctypes.c_uint32)]


def lib():
    L = ctypes.CDLL(str(build("build/libmetalio_logic.so")))
    L.ml_rot_portrait_to_panel.restype = None
    L.ml_rot_portrait_to_panel.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    L.ml_idx_to_panel.restype = None
    L.ml_idx_to_panel.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    L.ml_build_map.restype = ctypes.c_uint
    L.ml_build_map.argtypes = [ctypes.POINTER(ctypes.c_char_p), ctypes.c_uint, ctypes.c_char_p]
    L.ml_touch_classify.restype = ctypes.c_int
    L.ml_touch_classify.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
    L.ml_key_index_of.restype = ctypes.c_int
    L.ml_key_index_of.argtypes = [ctypes.c_int]
    L.ml_bq27220_soc.restype = ctypes.c_int
    L.ml_bq27220_soc.argtypes = [ctypes.c_uint16]
    L.ml_epd_init_step.restype = ctypes.c_int
    L.ml_epd_init_step.argtypes = [ctypes.c_uint, ctypes.POINTER(EpdStep)]
    L.ml_epd_ram_area.restype = None
    L.ml_epd_ram_area.argtypes = [ctypes.c_uint] * 4 + [ctypes.c_char_p] * 4
    L.ml_epd_lut_regs_of.restype = None
    L.ml_epd_lut_regs_of.argtypes = [ctypes.c_char_p, ctypes.POINTER(LutRegs)]
    L.ml_epd_analog_left_on.restype = ctypes.c_int
    L.ml_epd_analog_left_on.argtypes = [ctypes.c_uint8]
    L.ml_epd_pick_mode.restype = ctypes.c_int
    L.ml_epd_pick_mode.argtypes = [ctypes.c_int] * 5
    L.ml_epd_ctrl2.restype = ctypes.c_uint8
    L.ml_epd_ctrl2.argtypes = [ctypes.c_int, ctypes.c_int]
    L.ml_epd_lut_of_mode.restype = ctypes.c_int
    L.ml_epd_lut_of_mode.argtypes = [ctypes.c_int]
    L.ml_epd_lut_after.restype = ctypes.c_int
    L.ml_epd_lut_after.argtypes = [ctypes.c_int]
    L.ml_epd_post_full.restype = ctypes.c_int
    L.ml_epd_post_full.argtypes = [ctypes.c_int, ctypes.c_int]
    L.ml_epd_is_gray.restype = ctypes.c_int
    L.ml_epd_is_gray.argtypes = [ctypes.c_int]
    L.ml_region_from_scene.restype = ctypes.c_int
    L.ml_region_from_scene.argtypes = [ctypes.c_int] * 4 + [ctypes.POINTER(PRect)]
    L.ml_region_bytes.restype = ctypes.c_uint
    L.ml_region_bytes.argtypes = [ctypes.POINTER(PRect)]
    L.ml_region_is_whole.restype = ctypes.c_int
    L.ml_region_is_whole.argtypes = [ctypes.POINTER(PRect)]
    L.ml_idx_to_panel_region.restype = None
    L.ml_idx_to_panel_region.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(PRect), ctypes.c_char_p]
    L.ml_region_gather.restype = None
    L.ml_region_gather.argtypes = [ctypes.c_char_p, ctypes.POINTER(PRect), ctypes.c_char_p]
    L.ml_key_init.restype = None
    L.ml_key_init.argtypes = [ctypes.POINTER(Key)]
    L.ml_key_step.restype = ctypes.c_int
    L.ml_key_step.argtypes = [ctypes.POINTER(Key), ctypes.c_int, ctypes.c_uint32, ctypes.c_char_p]
    L.ml_ts_init.restype = None
    L.ml_ts_init.argtypes = [ctypes.POINTER(Ts)]
    L.ml_ts_step.restype = ctypes.c_int
    L.ml_ts_step.argtypes = [ctypes.POINTER(Ts), ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(TsEvent)]
    L.ml_recharge_init.restype = None
    L.ml_recharge_init.argtypes = [ctypes.POINTER(Recharge)]
    L.ml_recharge_step.restype = ctypes.c_int
    L.ml_recharge_step.argtypes = [ctypes.POINTER(Recharge), ctypes.c_int, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
    L.ml_recharge_next_ms.restype = ctypes.c_uint32
    L.ml_recharge_next_ms.argtypes = [ctypes.POINTER(Recharge), ctypes.c_int, ctypes.c_uint, ctypes.c_int, ctypes.c_uint32]
    L.ml_usb_init.restype = None
    L.ml_usb_init.argtypes = [ctypes.POINTER(Usb)]
    L.ml_usb_step.restype = ctypes.c_int
    L.ml_usb_step.argtypes = [ctypes.POINTER(Usb), ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    return L


def portrait_bit(img, lx, ly):
    """直向 480×800 的 1 bpp（MSB 在左、1＝白、每列 60 位元組）裡的一個像素。"""
    return (img[ly * 60 + (lx >> 3)] >> (7 - (lx & 7))) & 1


def panel_bit(img, px, py):
    return (img[py * 100 + (px >> 3)] >> (7 - (px & 7))) & 1


def ref_rotate(src):
    """獨立的參考實作（原廠 display_orient.cc portrait：px＝ly、py＝479－lx；dst 先全白）。"""
    dst = bytearray(b"\xff" * 48000)
    for ly in range(800):
        for lx in range(480):
            if not portrait_bit(src, lx, ly):
                px, py = ly, 479 - lx
                dst[py * 100 + (px >> 3)] &= ~(0x80 >> (px & 7)) & 0xFF
    return bytes(dst)


class Rotation(unittest.TestCase):
    """直向 480×800 ↔ 橫向面板 800×480：方向照原廠 display_orient.cc 的 portrait（DISPLAY_MIRROR_X／Y＝false、觸控原生直向）。"""

    def one_black(self, L, lx, ly):
        src = bytearray(b"\xff" * 48000)
        src[ly * 60 + (lx >> 3)] &= ~(0x80 >> (lx & 7)) & 0xFF
        out = ctypes.create_string_buffer(48000)
        L.ml_rot_portrait_to_panel(bytes(src), out)
        return bytes(out.raw)

    def black_pixels(self, img):
        return [(px, py) for py in range(480) for px in range(800) if not panel_bit(img, px, py)]

    def test_rotation_corners(self):
        L = lib()
        # 原廠：px＝邏輯 y、py＝479－邏輯 x。直向左上 (0,0) 在面板左下 (0,479)；直向右上 (479,0) 在面板左上 (0,0)；
        # 直向左下 (0,799) 在面板右下 (799,479)；直向右下 (479,799) 在面板右上 (799,0)。
        for (lx, ly), want in {(0, 0): (0, 479), (479, 0): (0, 0), (0, 799): (799, 479), (479, 799): (799, 0)}.items():
            with self.subTest(portrait=(lx, ly)):
                self.assertEqual(self.black_pixels(self.one_black(L, lx, ly)), [want])

    def test_the_whole_image_matches_an_independent_reference(self):
        L = lib()
        rnd = random.Random(7)
        src = bytes(rnd.randrange(256) for _ in range(48000))
        out = ctypes.create_string_buffer(48000)
        L.ml_rot_portrait_to_panel(src, out)
        self.assertEqual(out.raw, ref_rotate(src))

    def test_palette_index_framebuffer_goes_straight_to_the_same_panel_bytes(self):
        L = lib()
        rnd = random.Random(11)
        idx = bytes(rnd.randrange(2) for _ in range(480 * 800))                 # palette ["white","black"]：0＝白、1＝黑
        m = ctypes.create_string_buffer(16)
        names = (ctypes.c_char_p * 2)(b"white", b"black")
        self.assertEqual(L.ml_build_map(names, 2, m), 0)
        self.assertEqual(list(m.raw[:2]), [1, 0])
        packed = bytearray(48000)                                              # 先打包成直向 1 bpp（1＝白）
        for i, v in enumerate(idx):
            if v == 0:
                packed[i // 8] |= 0x80 >> (i % 8)
        out = ctypes.create_string_buffer(48000)
        L.ml_idx_to_panel(idx, m, out)
        self.assertEqual(out.raw, ref_rotate(bytes(packed)))

    def test_unknown_palette_colours_are_counted_not_shown_as_black_silently(self):
        L = lib()
        m = ctypes.create_string_buffer(16)
        names = (ctypes.c_char_p * 3)(b"white", b"red", b"black")
        self.assertEqual(L.ml_build_map(names, 3, m), 1)

    def test_an_all_white_frame_is_all_ones_and_all_black_is_all_zeros(self):
        L = lib()
        m = ctypes.create_string_buffer(16)
        names = (ctypes.c_char_p * 2)(b"white", b"black")
        L.ml_build_map(names, 2, m)
        out = ctypes.create_string_buffer(48000)
        L.ml_idx_to_panel(bytes(480 * 800), m, out)
        self.assertEqual(out.raw, b"\xff" * 48000)
        L.ml_idx_to_panel(b"\x01" * (480 * 800), m, out)
        self.assertEqual(out.raw, bytes(48000))


class TouchClassify(unittest.TestCase):
    def cls(self, L, x, y):
        ox, oy = ctypes.c_int(-1), ctypes.c_int(-1)
        r = L.ml_touch_classify(x, y, ctypes.byref(ox), ctypes.byref(oy))
        return r, ox.value, oy.value

    # lib 的列舉值：ML_TOUCH_NONE 0、ML_TOUCH_SCREEN 1、ML_KEY_LEFT 2、ML_KEY_MIDDLE 3、ML_KEY_RIGHT 4（板子層只用實體位置命名）
    NONE, SCREEN, LEFT, MIDDLE, RIGHT = 0, 1, 2, 3, 4

    def test_touch_classify(self):
        L = lib()
        self.assertEqual(self.cls(L, 80, 900)[0], self.LEFT)
        self.assertEqual(self.cls(L, 400, 900)[0], self.MIDDLE)    # 真機 2026-11-24：x＝400 是中間那顆灰色膠囊（原廠 config.h 的註解相反，SOURCE.md 偏差 56）
        self.assertEqual(self.cls(L, 240, 900)[0], self.RIGHT)     # 真機 2026-11-24：x＝240 是右邊那顆
        self.assertEqual(self.cls(L, 100, 100), (self.SCREEN, 100, 100))
        self.assertEqual(self.cls(L, 500, 100)[0], self.NONE)

    def test_the_middle_key_is_previous_page_and_the_right_key_is_next_page(self):
        """從座標一路到用途：x＝400 → 中鍵 → 上一頁、x＝240 → 右鍵 → 下一頁（用途只在系統層的按鍵表，板子層不認識）。"""
        L = lib()
        idx = lambda x: L.ml_key_index_of(self.cls(L, x, 900)[0])
        sysmain = (ROOT / "firmware/idf/metalio/main/system_main.cpp").read_text(encoding="utf-8")
        pkey = dict(re.findall(r"case (ML_KEYIDX_\w+): return (EW_PKEY_\w+);", sysmain))
        self.assertEqual(pkey["ML_KEYIDX_LEFT"], "EW_PKEY_LEFT")
        self.assertEqual(pkey["ML_KEYIDX_MIDDLE"], "EW_PKEY_MIDDLE")
        self.assertEqual(pkey["ML_KEYIDX_RIGHT"], "EW_PKEY_RIGHT")
        self.assertEqual(idx(400), 1)
        self.assertEqual(idx(240), 2)
        keyroute = (ROOT / "firmware/ew_system/keyroute.c").read_text(encoding="utf-8")
        self.assertRegex(keyroute, r"role\[EW_PKEY_MIDDLE\] = EW_ROLE_PREV;")
        self.assertRegex(keyroute, r"role\[EW_PKEY_RIGHT\] = EW_ROLE_NEXT;")
        source = (ROOT / "firmware/idf/metalio/components/metalio_board/SOURCE.md").read_text(encoding="utf-8")
        self.assertRegex(source, r"(?m)^\| 56 \| 蓋板中鍵與右鍵的座標")
        self.assertNotIn("中鍵與右鍵順序", source[source.index("## 還沒在真機驗過"):])
        for gone in ("ML_KEY_PREV", "ML_KEY_NEXT", "ML_KEYIDX_PREV", "ML_KEYIDX_NEXT", "ML_KEY_HOME", "ML_KEYIDX_HOME"):
            for f in (ROOT / "firmware/idf/metalio").rglob("*"):
                if f.suffix in (".c", ".cpp", ".h", ".hpp"):
                    self.assertNotIn(gone, f.read_text(encoding="utf-8"), (gone, str(f)))

    def test_screen_edges_are_screen_and_the_first_row_outside_is_a_key(self):
        L = lib()
        self.assertEqual(self.cls(L, 0, 0), (self.SCREEN, 0, 0))
        self.assertEqual(self.cls(L, 479, 799), (self.SCREEN, 479, 799))
        self.assertEqual(self.cls(L, 479, 800)[0], self.MIDDLE)    # y≥800 不是觸控事件、也不丟掉：是鍵
        self.assertEqual(self.cls(L, 0, 800)[0], self.LEFT)

    def test_keys_are_chosen_by_the_nearest_x_and_never_become_screen_touches(self):
        L = lib()
        for x in range(0, 480):
            for y in (800, 900, 1000):
                c = self.cls(L, x, y)[0]
                want = min(((abs(x - 80), 80, self.LEFT), (abs(x - 240), 240, self.RIGHT), (abs(x - 400), 400, self.MIDDLE)))[2]   # 平手取 x 較小的
                self.assertEqual(c, want, (x, y))
        self.assertEqual(self.cls(L, 81, 899)[0], self.LEFT)       # 原廠只認恰好相等；我們容許偏差（SOURCE.md 記錄）

    def test_invalid_points_are_none(self):
        L = lib()
        for x, y in ((-1, 10), (480, 10), (10, -1), (10, 5000), (479, 4096)):
            self.assertEqual(self.cls(L, x, y)[0], self.NONE, (x, y))

    def test_key_indices_follow_the_declaration_order_in_the_toml(self):
        L = lib()
        ids = [c["id"] for c in toml_board()["capability"] if c["kind"] == "input.button"]
        # 固定索引 ML_KEYIDX_*：左＝0（系統保留，不宣告）、其餘照宣告順序接下去
        self.assertEqual(ids, ["prev", "next", "vol_up", "vol_down", "side"])
        self.assertEqual([L.ml_key_index_of(c) for c in (self.LEFT, self.MIDDLE, self.RIGHT)], [0, 1, 2])
        self.assertEqual([L.ml_key_index_of(c) for c in (self.NONE, self.SCREEN)], [-1, -1])


class Battery(unittest.TestCase):
    def test_soc_table(self):
        L = lib()
        self.assertGreaterEqual(L.ml_bq27220_soc(4362), 95)        # [DEV] 實測滿電 4362 mV，原廠顯示 99%
        self.assertEqual(L.ml_bq27220_soc(3300), 0)
        self.assertEqual(L.ml_bq27220_soc(3000), 0)
        self.assertEqual(L.ml_bq27220_soc(4330), 100)              # [CZ] docs/battery-soc-and-charge.md：4330 mV＝100%
        self.assertEqual(L.ml_bq27220_soc(65535), 100)
        mid = L.ml_bq27220_soc((3300 + 4330) // 2)
        self.assertIn(mid, (49, 50, 51))
        last = -1
        for mv in range(3000, 4500):
            s = L.ml_bq27220_soc(mv)
            self.assertGreaterEqual(s, last)
            self.assertTrue(0 <= s <= 100)
            last = s


class UsbPresent(unittest.TestCase):
    """USB 有沒有接（偏差 51）：一個判斷、三種證據（充電晶片的輸入狀態、充電狀態、USB-Serial/JTAG 看到主機的 SOF），任一種成立就算接著；
    證據消失之後再撐 ML_USB_HOLD_MS（主機把閒置的序列埠 suspend、電池充飽終止時三種證據都會暫時沒有）。
    真機 2026-11-24：接著電腦、枚舉成序列埠，`vbus=0`：原廠初始化關了 DPDM 自動偵測，VBUS_STAT 常為 0。"""

    def setUp(self):
        self.L = lib()
        self.s = Usb()
        self.L.ml_usb_init(ctypes.byref(self.s))

    def step(self, now, vbus=0, chg=0, host=0):
        return self.L.ml_usb_step(ctypes.byref(self.s), now, vbus, chg, host)

    def test_starts_absent_with_no_evidence(self):
        self.assertEqual(self.step(0), 0)
        self.assertEqual(self.step(10 * 60000), 0)

    def test_the_host_alone_is_enough_even_when_the_charger_says_no_input_and_not_charging(self):
        self.assertEqual(self.step(1000, vbus=0, chg=0, host=1), 1)      # 真機：充飽終止（chg＝0）、VBUS_STAT＝0、但主機在

    def test_each_charger_signal_alone_is_enough(self):
        self.assertEqual(self.step(1000, vbus=1), 1)
        self.setUp()
        self.assertEqual(self.step(1000, chg=2), 1)                      # 恆壓充電：一定有輸入

    def test_unreadable_charger_registers_are_not_evidence(self):
        self.assertEqual(self.step(1000, vbus=-1, chg=-1, host=0), 0)
        self.assertEqual(self.step(2000, vbus=-1, chg=-1, host=1), 1)    # 讀不到暫存器，主機還在：照樣算接著

    def test_it_holds_for_the_hold_time_after_the_last_evidence(self):
        self.assertEqual(self.step(1000, host=1), 1)
        hold = ctypes.c_uint32.in_dll(self.L, "ml_usb_hold_ms").value
        self.assertEqual(hold, 300000)
        self.assertEqual(self.step(1000 + hold - 1), 1)                  # SOF 暫時沒有（主機 suspend）：還算接著
        self.assertEqual(self.step(1000 + hold), 0)                      # 滿了才放手
        self.assertEqual(self.step(1000 + hold + 5000, host=1), 1)       # 回來就重算

    def test_fresh_evidence_extends_the_hold(self):
        self.step(0, host=1)
        self.step(200000, vbus=1)
        self.assertEqual(self.step(200000 + 299999), 1)
        self.assertEqual(self.step(200000 + 300000), 0)

    def test_the_clock_wraps_around_without_a_false_absent_or_present(self):
        t = 0xFFFFFFFF - 1000
        self.assertEqual(self.step(t, host=1), 1)
        self.assertEqual(self.step(t + 5000), 1)                         # 繞過 2^32
        self.assertEqual(self.step(t + 300000), 0)


class RechargeKick(unittest.TestCase):
    """偏差 45：再充 kick 只在有 VBUS 時做，kick 不起作用就退避（原廠每 2.7 秒無條件 kick）。"""

    def setUp(self):
        self.L = lib()
        self.s = Recharge()
        self.L.ml_recharge_init(ctypes.byref(self.s))

    def step(self, now, vbus=1, stat=0, ma=0, below=1):
        return self.L.ml_recharge_step(ctypes.byref(self.s), vbus, stat, ma, below, now)

    def next_ms(self, now, vbus=1, stat=0, below=1):
        return self.L.ml_recharge_next_ms(ctypes.byref(self.s), vbus, stat, below, now)

    def test_no_kick_without_vbus(self):
        for i in range(20):
            self.assertEqual(self.step(i * 2700, vbus=0), 0)
        self.assertEqual(self.next_ms(0, vbus=0), 10000)

    def test_no_kick_when_charging_busy_or_full(self):
        self.assertEqual(self.step(0, stat=1), 0)
        self.assertEqual(self.step(0, ma=5), 0)          # 電流 ≥ 5 mA
        self.assertEqual(self.step(0, ma=4), 1)          # < 5 mA 才算
        self.assertEqual(self.step(0, below=0), 0)       # 電壓不在截止以下

    def test_three_failed_kicks_then_ten_minute_backoff(self):
        t = 0
        kicks = []
        for _ in range(3):
            kicks.append(self.step(t))
            self.assertEqual(self.next_ms(t + 1), 2000 if len(kicks) < 3 else 10000)
            t += 2700
        self.assertEqual(kicks, [1, 1, 1])
        t0 = t - 2700                                    # 第三次 kick 的時間
        for dt in range(0, 600000, 2700):                # 退避期間不 kick，週期是閒置的 10 秒
            self.assertEqual(self.step(t0 + 1 + dt), 0)
            self.assertEqual(self.next_ms(t0 + 1 + dt), 10000)
        self.assertEqual(self.step(t0 + 600000), 1)      # 10 分鐘後再試，又是 3 次
        self.assertEqual(self.step(t0 + 602700), 1)
        self.assertEqual(self.step(t0 + 605400), 1)
        self.assertEqual(self.step(t0 + 608100), 0)

    def test_charging_or_unplug_resets_the_count(self):
        self.assertEqual((self.step(0), self.step(1)), (1, 1))
        self.assertEqual(self.step(2, stat=1), 0)        # 開始充電
        self.assertEqual((self.step(3), self.step(4), self.step(5), self.step(6)), (1, 1, 1, 0))
        self.L.ml_recharge_init(ctypes.byref(self.s))
        self.assertEqual((self.step(0), self.step(1)), (1, 1))
        self.assertEqual(self.step(2, vbus=0), 0)        # 拔掉
        self.assertEqual(self.step(3), 1)
        self.assertEqual(self.step(4, vbus=0), 0)        # 退避中拔掉也重算
        self.assertEqual((self.step(5), self.step(6), self.step(7), self.step(8)), (1, 1, 1, 0))
        self.assertEqual(self.step(9, vbus=0), 0)
        self.assertEqual(self.step(10), 1)

    def test_fast_cadence_only_when_a_kick_may_be_due(self):
        self.assertEqual(self.next_ms(0), 2000)
        self.assertEqual(self.next_ms(0, stat=1), 10000)
        self.assertEqual(self.next_ms(0, below=0), 10000)

    def test_backoff_survives_the_ms_counter_wrapping(self):
        t = 0xFFFFFFFF - 1000
        for i in range(3):
            self.assertEqual(self.step(t + i), 1)
        self.assertEqual(self.step((t + 300000) & 0xFFFFFFFF), 0)
        self.assertEqual(self.step((t + 600003) & 0xFFFFFFFF), 1)

    def test_the_charger_task_uses_it_and_keeps_the_uv_protection(self):
        ch = code(BOARD / "charger.cpp")
        body = ch[ch.index("void vreg_task("):]
        self.assertIn("ml_recharge_step(", body)
        self.assertIn("ml_recharge_next_ms(", body)
        self.assertNotIn("idle && ima < 5", body)
        self.assertIn("kUvBatfetShutdownMv", body)
        self.assertIn("write_byte(REG_CHG_CTRL3, 0x01)", body)   # 欠壓 BATFET 保護照原廠
        self.assertEqual(ch.count("ml_recharge_step("), 1)


class Ssd1677(unittest.TestCase):
    """SSD1677 的命令序列照原廠 esp_lcd_panel_ssd1677.c（SSD1677_EPD_OPT_PATH＝0）：序列表與視窗算法是純函式，LUT 是原廠檔案的逐位元組複製。"""

    def test_init_sequence_matches_the_factory_driver(self):
        L = lib()
        got = []
        for i in range(32):
            s = EpdStep()
            if L.ml_epd_init_step(i, ctypes.byref(s)) != 0:
                break
            got.append((s.cmd, list(s.params[:s.n]), s.delay_ms))
        self.assertEqual(got, EPD_INIT)

    def test_full_panel_ram_area(self):
        L = lib()
        ramx, ramy, xc, yc = (ctypes.create_string_buffer(n) for n in (4, 4, 2, 2))
        L.ml_epd_ram_area(0, 0, 800, 480, ramx, ramy, xc, yc)
        # 原廠 epaper_set_ram_area：yrev＝480－0－480＝0；RAMX 0..799；RAMY 起點＝yrev+h-1＝479（Y 遞減）、終點＝yrev＝0
        self.assertEqual(list(ramx.raw), [0x00, 0x00, 0x1F, 0x03])
        self.assertEqual(list(ramy.raw), [0xDF, 0x01, 0x00, 0x00])
        self.assertEqual(list(xc.raw), [0x00, 0x00])
        self.assertEqual(list(yc.raw), [0xDF, 0x01])

    def test_a_window_reverses_y(self):
        L = lib()
        ramx, ramy, xc, yc = (ctypes.create_string_buffer(n) for n in (4, 4, 2, 2))
        L.ml_epd_ram_area(8, 100, 16, 50, ramx, ramy, xc, yc)
        yrev = 480 - 100 - 50
        self.assertEqual(list(ramx.raw), [8, 0, 23, 0])
        self.assertEqual(list(ramy.raw), [(yrev + 49) & 0xFF, (yrev + 49) >> 8, yrev & 0xFF, yrev >> 8])
        self.assertEqual(list(yc.raw), [(yrev + 49) & 0xFF, (yrev + 49) >> 8])

    def lut(self, name):
        t = (BOARD / name).read_text(encoding="utf-8")
        body = re.search(r"#if 1(.*?)#elif", t, re.S).group(1)                 # 啟用中的那一份
        arr = re.search(r"\{(.*?)\};", body, re.S).group(1)
        nums = [int(x, 16) for x in re.findall(r"0x[0-9A-Fa-f]+", re.sub(r"//.*", "", arr))]
        self.assertEqual(len(nums), 112)
        return nums

    def test_the_lut_headers_are_byte_for_byte_the_factory_files(self):
        for name, want in LUT_SHA256.items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((BOARD / name).read_bytes()).hexdigest(), want)

    def test_lut_registers_come_from_the_tail_of_the_active_lut(self):
        L = lib()
        for name, (gate, source, vcom) in LUT_TAIL.items():
            with self.subTest(file=name):
                nums = self.lut(name)
                r = LutRegs()
                L.ml_epd_lut_regs_of(bytes(nums), ctypes.byref(r))
                self.assertEqual((r.gate, list(r.source), r.vcom), (gate, source, vcom))
                self.assertEqual((nums[105], nums[106:109], nums[109]), (gate, source, vcom))

    def test_the_4_gray_lut_is_the_factory_file_and_its_registers_come_from_its_tail(self):
        t = (BOARD / "epd_lut_4gray.h").read_text(encoding="utf-8")
        arr = re.search(r"kEpdLut4Gray\[112\] = \{(.*?)\};", t, re.S).group(1)
        nums = [int(x, 16) for x in re.findall(r"0x[0-9A-Fa-f]+", re.sub(r"//.*", "", arr))]
        self.assertEqual(len(nums), 112)
        self.assertIn("#define EPD_LUT_4GRAY_WAVE_BYTES 105", t)
        L = lib()
        r = LutRegs()
        L.ml_epd_lut_regs_of(bytes(nums), ctypes.byref(r))
        self.assertEqual((r.gate, list(r.source), r.vcom), (0x17, [0x41, 0xA8, 0x32], 0x30))

    def test_the_driver_source_uses_the_factory_control_bytes(self):
        c = code(BOARD / "ssd1677.c")
        h = code(BOARD / "metalio_logic.h")
        for d in ("ML_EPD_CTRL2_FULL 0xC7", "ML_EPD_CTRL2_PARTIAL 0xCF", "ML_EPD_CTRL2_FULL_OPT 0xC4", "ML_EPD_CTRL2_PARTIAL_OPT 0xCC",
                  "ML_EPD_CTRL2_FULL_FAST 0xD7", "ML_EPD_CTRL2_GRAY 0xCC", "ML_EPD_CTRL2_POWER_OFF 0x83", "ML_EPD_TEMP_FAST 0x6A",
                  "ML_EPD_CMD_TEMP_WRITE 0x1A", "ML_EPD_BORDER_PARTIAL 0x80", "ML_EPD_POST_FULL_PARAM 0x01", "ML_EPD_CMD_POST_FULL 0x3F",
                  "ML_EPD_CTRL1_NORMAL 0x00", "ML_EPD_CMD_CTRL1 0x21"):
            self.assertIn("#define " + d, h, d)
        full = c[c.index("esp_err_t ssd1677_present_full"):c.index("esp_err_t ssd1677_present_partial")]
        # 整頁：先 0x26 再 0x24、（FULL_FAST）寫溫度暫存器、LUT、0x22／0x20／等 BUSY／0x3F（activate）
        order = [full.index(t) for t in ("ML_EPD_CMD_WRITE_RED", "ML_EPD_CMD_WRITE_BW", "ML_EPD_CMD_TEMP_WRITE", "ensure_lut", "return activate")]
        self.assertEqual(order, sorted(order))
        act = c[c.index("static esp_err_t activate"):c.index("esp_err_t ssd1677_present_full")]
        order = [act.index(t) for t in ("ML_EPD_CMD_CTRL2", "ML_EPD_CMD_ACTIVATE", "wait_busy", "ML_EPD_CMD_POST_FULL")]
        self.assertEqual(order, sorted(order))
        self.assertIn("ml_epd_post_full(mode, d->opt)", act)               # 0x3F 只在非優化路徑、非局刷
        part = c[c.index("esp_err_t ssd1677_present_partial"):c.index("esp_err_t ssd1677_present_gray")]
        order = [part.index(t) for t in ("ML_EPD_CMD_BORDER", "region_data", "ML_EPD_CMD_WRITE_BW", "ML_LUT_PARTIAL", "return activate")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("ML_EPD_CMD_WRITE_RED", part)                   # 局刷只寫 0x24（原廠 DrawPartialDirty）；0x26 由下一次 frame_begin 的收尾寫（flush_pending）
        self.assertIn("BUSY_TIMEOUT_PARTIAL_MS", part)
        fp = c[c.index("static esp_err_t flush_pending"):c.index("esp_err_t ssd1677_new")]
        self.assertLess(fp.index("ML_EPD_CMD_WRITE_RED"), fp.index("ML_EPD_CMD_WRITE_BW"))      # 和原廠 WriteBothPlanes 同順序：0x26 先、0x24 後

    def test_gray_follows_the_factory_overlay_order(self):
        c = code(BOARD / "ssd1677.c")
        g = c[c.index("esp_err_t ssd1677_present_gray"):c.index("uint32_t ssd1677_last_busy_ms")]
        order = [g.index(t) for t in ("ML_EPD_CMD_WRITE_BW", "ML_EPD_CMD_WRITE_RED", "ML_LUT_GRAY", "ML_EPD_CMD_CTRL1", "ML_RM_GRAY", "d->frame", "ssd1677_power_down")]
        self.assertEqual(order, sorted(order))       # 0x24＝LSB、0x26＝MSB、灰 LUT、CTRL1 正常、0xCC 刷新、cleanup 兩個平面寫回影子、最後關類比

    def test_every_present_needs_frame_begin_first_and_a_partial_never_follows_a_dropped_cleanup(self):
        c = code(BOARD / "ssd1677.c")
        for name, nxt in (("ssd1677_present_full", "ssd1677_present_partial"), ("ssd1677_present_partial", "ssd1677_present_gray")):
            body = c[c.index("esp_err_t " + name):c.index("esp_err_t " + nxt)]
            self.assertIn("!d->in_edit", body, name)
            self.assertIn("ESP_ERR_INVALID_STATE", body, name)
        self.assertIn("d->unsynced", c[c.index("esp_err_t ssd1677_present_partial"):c.index("esp_err_t ssd1677_present_gray")])
        b = code(BOARD / "board_display.cpp")
        self.assertLess(b.index("ssd1677_frame_begin"), b.index("ml_idx_to_panel_region"))   # 先收尾，才動影子（收尾要用舊影子）
        self.assertIn("mode == ML_RM_PARTIAL, &frame", b)                                   # 只有接下來真的局刷才要收尾

    def test_the_opt_path_is_off_by_default_and_its_analog_is_always_turned_off_again(self):
        b = code(BOARD / "board_display.cpp")
        self.assertIn("#if defined(CONFIG_METALIO_EPD_OPT_PATH)", b)
        self.assertIn("ssd1677_set_opt_path(g_epd, true)", b)
        self.assertEqual(b.count("ssd1677_set_opt_path("), 2)                               # Kconfig 一次、display_set_opt_path 一次
        self.assertIn("ssd1677_power_down", b[b.index("void settle_cb"):b.index("void arm_settle() {")])
        self.assertIn("ssd1677_power_down", b[b.index("void display_freeze"):b.index("const PresentStats")])
        k = (IDF / "main" / "Kconfig.projbuild").read_text(encoding="utf-8")
        self.assertRegex(k, r"config METALIO_EPD_OPT_PATH\n\s+bool[^\n]*\n\s+default n")
        L = lib()
        self.assertEqual([L.ml_epd_analog_left_on(x) for x in (0xC4, 0xCC, 0xC7, 0xCF, 0xD7, 0x83, 0xE0)], [1, 1, 0, 0, 0, 0, 1])   # 0xE0＝上電序列，刷完當然開著

    def test_reset_and_init_timings_follow_metalio_epd_cc(self):
        c = code(BOARD / "ssd1677.c")
        reset = c[c.index("static esp_err_t hw_reset"):c.index("static esp_err_t init_panel")]
        self.assertEqual(re.findall(r"gpio_set_level\(d->rst, (\d)\);\s*vTaskDelay\(pdMS_TO_TICKS\((\d+)\)\)", reset), [("0", "10"), ("1", "10")])   # 低 10 ms、高 10 ms
        start = c[c.index("esp_err_t ssd1677_start"):c.index("bool ssd1677_analog_on")]
        self.assertEqual(re.findall(r"vTaskDelay\(pdMS_TO_TICKS\((\d+)\)\)", start), ["100", "100"])    # reset 後 100 ms、init 後 100 ms
        self.assertLess(start.index("hw_reset"), start.index("init_panel"))

    def test_the_spi_bus_is_spi3_at_10_mhz_in_mode_0(self):
        c = code(BOARD / "board_display.cpp")
        self.assertIn("SPI3_HOST", c)
        self.assertRegex(code(PINS_H), r"#define ML_EPD_SPI_HZ 10000000")
        s = code(BOARD / "ssd1677.c")
        self.assertIn(".spi_mode = 0", s)
        self.assertIn(".max_transfer_sz = ML_PANEL_BYTES + 8", s)
        self.assertIn(".trans_queue_depth = 10", s)

    def test_busy_waits_have_an_upper_bound_and_log_instead_of_hanging(self):
        c = code(BOARD / "ssd1677.c")
        w = c[c.index("static esp_err_t wait_busy"):c.index("static esp_err_t tx(")]
        self.assertRegex(w, r"while \(gpio_get_level\(d->busy\)\) \{\s*if \(\(uint32_t\)\(\(esp_timer_get_time\(\) - t0\) / 1000\) >= timeout_ms\) \{[^}]*ESP_LOGE[^}]*return ESP_ERR_TIMEOUT;")   # 迴圈裡每一圈都檢查上限
        self.assertIn("ESP_ERR_TIMEOUT", w)
        self.assertIn("ESP_LOGE", w)
        self.assertIn("esp_timer_get_time", w)
        for name in ("BUSY_TIMEOUT_RESET_MS", "BUSY_TIMEOUT_LUT_MS", "BUSY_TIMEOUT_FULL_MS", "BUSY_TIMEOUT_PARTIAL_MS", "BUSY_TIMEOUT_IDLE_MS"):
            self.assertRegex(c, r"#define %s \d+u" % name)
        self.assertEqual(len(re.findall(r"gpio_get_level\(d->busy\)", c)), 1)    # 只有這一個等待迴圈，沒有別處無限輪詢 BUSY
        # 失敗之後的面板：下一次從硬體重置重來，而且一定整頁
        d = code(BOARD / "board_display.cpp")
        self.assertIn("g_started = false", d)
        self.assertIn("g_panel_known = false", d)


# 原廠 esp_lcd_ssd1677_refresh_mode_t 的順序（FULL、FULL_FAST、PARTIAL、STANDBY、GRAY）；LUT 編號：沒有、快刷、局刷、4 灰
RM_FULL, RM_FULL_FAST, RM_PARTIAL, RM_STANDBY, RM_GRAY = range(5)
LUT_NONE, LUT_FAST, LUT_PARTIAL, LUT_GRAY = range(4)


class RefreshModes(unittest.TestCase):
    """原廠五種刷新模式的 0x22 位元組、LUT 切換、全刷後的 0x3F：照 esp_lcd_panel_ssd1677.c epaper_panel_refresh_screen 與 esp_lcd_ssd1677_commands.h 逐項核對。"""

    def test_ctrl2_bytes_of_the_legacy_and_the_optimised_path(self):
        L = lib()
        want = {   # (legacy, optimised)：SSD1677_EPD_OPT_PATH＝0／1
            RM_FULL: (0xC7, 0xC4), RM_STANDBY: (0xC7, 0xC4), RM_PARTIAL: (0xCF, 0xCC),
            RM_FULL_FAST: (0xD7, 0xD7), RM_GRAY: (0xCC, 0xCC),
        }
        for mode, (legacy, opt) in want.items():
            with self.subTest(mode=mode):
                self.assertEqual(L.ml_epd_ctrl2(mode, 0), legacy)
                self.assertEqual(L.ml_epd_ctrl2(mode, 1), opt)
        self.assertEqual(L.ml_epd_ctrl2(99, 0), 0)                  # 不認得的模式不送任何東西（驅動拒絕）

    def test_lut_switch_follows_the_factory_rules(self):
        L = lib()
        # 原廠：GRAY→灰 LUT；FULL、STANDBY、FULL_FAST 都先載快刷 LUT（FULL_FAST 的 0xD7 再從 OTP 載一次）；PARTIAL→局刷 LUT
        self.assertEqual([L.ml_epd_lut_of_mode(m) for m in (RM_FULL, RM_FULL_FAST, RM_PARTIAL, RM_STANDBY, RM_GRAY)],
                         [LUT_FAST, LUT_FAST, LUT_PARTIAL, LUT_FAST, LUT_GRAY])
        # 刷完之後晶片裡是哪一份：FULL_FAST 的 0xD7 把 OTP 波形載進來蓋掉我們寫的（偏差），其他都是剛載的那一份
        self.assertEqual([L.ml_epd_lut_after(m) for m in (RM_FULL, RM_FULL_FAST, RM_PARTIAL, RM_STANDBY, RM_GRAY)],
                         [LUT_FAST, LUT_NONE, LUT_PARTIAL, LUT_FAST, LUT_GRAY])

    def test_post_full_option_is_only_written_on_the_legacy_path_and_never_after_a_partial_refresh(self):
        L = lib()
        for mode in (RM_FULL, RM_FULL_FAST, RM_STANDBY, RM_GRAY):
            self.assertEqual(L.ml_epd_post_full(mode, 0), 1, mode)    # 原廠 full_sync 區塊（含 GRAY）：BUSY 之後補 0x3F 0x01
            self.assertEqual(L.ml_epd_post_full(mode, 1), 0, mode)    # 優化檔不補
        self.assertEqual(L.ml_epd_post_full(RM_PARTIAL, 0), 0)
        self.assertEqual(L.ml_epd_post_full(RM_PARTIAL, 1), 0)

    def test_only_gray_needs_the_second_plane_and_ctrl1(self):
        L = lib()
        self.assertEqual([L.ml_epd_is_gray(m) for m in range(5)], [0, 0, 0, 0, 1])

    def test_pick_mode_never_trusts_a_panel_it_does_not_know(self):
        L = lib()
        pick = lambda partial, fast, standby, known, failed: L.ml_epd_pick_mode(partial, fast, standby, known, failed)
        self.assertEqual(pick(1, 0, 0, 1, 0), RM_PARTIAL)
        self.assertEqual(pick(0, 0, 0, 1, 0), RM_FULL)
        self.assertEqual(pick(0, 1, 0, 1, 0), RM_FULL_FAST)           # 核心要求快速整頁（清殘影）：面板可信才用
        self.assertEqual(pick(0, 0, 1, 1, 0), RM_STANDBY)             # 待機頁／關機畫面
        self.assertEqual(pick(1, 0, 0, 0, 0), RM_FULL)                # 面板內容不明：局部改整頁
        self.assertEqual(pick(1, 0, 0, 1, 1), RM_FULL)                # 上一次失敗：整頁
        self.assertEqual(pick(0, 1, 0, 0, 0), RM_FULL)                # 面板不可信時不用快速（要一次洗乾淨）
        self.assertEqual(pick(0, 1, 0, 1, 1), RM_FULL)
        self.assertEqual(pick(0, 1, 1, 1, 0), RM_STANDBY)             # 待機優先於快速
        self.assertEqual(pick(1, 1, 1, 1, 0), RM_PARTIAL)             # 局部優先（核心不會同時要求，這裡只定順序）


def region_of_scene(L, x, y, w, h):
    r = PRect()
    rc = L.ml_region_from_scene(x, y, w, h, ctypes.byref(r))
    return rc, r.tup()


class Region(unittest.TestCase):
    """局部刷新只送改變的那一塊：直向場景的矩形換成面板的矩形（x 對齊 8 個像素），只轉換與送出那一塊。"""

    def test_scene_rect_to_panel_rect_follows_the_rotation(self):
        L = lib()
        # 面板 px＝場景 y、py＝479－場景 x；面板 x 方向對齊 8
        self.assertEqual(region_of_scene(L, 0, 0, 480, 800), (0, (0, 0, 800, 480)))                 # 整頁
        self.assertEqual(region_of_scene(L, 100, 10, 50, 20), (0, (8, 330, 24, 50)))                  # px 10..29→8..31；py 480-150=330、高＝50（場景寬）
        self.assertEqual(region_of_scene(L, 479, 799, 1, 1), (0, (792, 0, 8, 1)))                     # 右下角一個像素
        self.assertEqual(region_of_scene(L, 0, 0, 1, 1), (0, (0, 479, 8, 1)))                         # 左上角一個像素
        self.assertEqual(region_of_scene(L, 10, 16, 5, 8), (0, (16, 465, 8, 5)))                      # 已經對齊的不放大

    def test_out_of_range_and_empty_rects(self):
        L = lib()
        self.assertEqual(region_of_scene(L, 0, 0, 0, 10)[0], -1)
        self.assertEqual(region_of_scene(L, 0, 0, 10, 0)[0], -1)
        self.assertEqual(region_of_scene(L, -5, -5, 10, 10), (0, (0, 475, 8, 5)))                     # 夾到螢幕內：x 0..4、y 0..4
        self.assertEqual(region_of_scene(L, 470, 790, 100, 100), (0, (784, 0, 16, 10)))               # x 470..479、y 790..799
        self.assertEqual(region_of_scene(L, 480, 0, 10, 10)[0], -1)
        self.assertEqual(region_of_scene(L, 0, 800, 10, 10)[0], -1)

    def test_region_is_always_inside_the_panel_aligned_and_covers_the_scene_rect(self):
        L = lib()
        rnd = random.Random(5)
        for _ in range(2000):
            x, y = rnd.randrange(480), rnd.randrange(800)
            w, h = rnd.randrange(1, 481 - x), rnd.randrange(1, 801 - y)
            rc, (px, py, pw, ph) = region_of_scene(L, x, y, w, h)
            self.assertEqual(rc, 0)
            self.assertEqual((px % 8, pw % 8), (0, 0))
            self.assertTrue(0 <= px and px + pw <= 800 and 0 <= py and py + ph <= 480 and pw > 0 and ph > 0)
            self.assertTrue(px <= y and y + h <= px + pw)                      # 蓋住場景的 y 範圍
            self.assertEqual((py, ph), (480 - x - w, w))                       # 面板 y 範圍正好是場景 x 範圍轉過來

    def test_whole_panel_and_byte_count(self):
        L = lib()
        r = PRect(0, 0, 800, 480)
        self.assertEqual(L.ml_region_is_whole(ctypes.byref(r)), 1)
        self.assertEqual(L.ml_region_bytes(ctypes.byref(r)), 48000)
        r = PRect(8, 330, 24, 50)
        self.assertEqual(L.ml_region_is_whole(ctypes.byref(r)), 0)
        self.assertEqual(L.ml_region_bytes(ctypes.byref(r)), 3 * 50)

    def full(self, L, idx, names=(b"white", b"black")):
        m = ctypes.create_string_buffer(16)
        L.ml_build_map((ctypes.c_char_p * 2)(*names), 2, m)
        out = ctypes.create_string_buffer(48000)
        L.ml_idx_to_panel(idx, m, out)
        return m, out

    def test_converting_only_the_region_gives_exactly_the_same_panel_bytes_as_converting_everything(self):
        L = lib()
        rnd = random.Random(21)
        for _ in range(40):
            old = bytearray(rnd.randrange(2) for _ in range(480 * 800))
            x, y = rnd.randrange(480), rnd.randrange(800)
            w, h = rnd.randrange(1, min(481 - x, 200)), rnd.randrange(1, min(801 - y, 300))
            new = bytearray(old)
            for yy in range(y, y + h):                                          # 新畫面只在這個矩形裡和舊的不同
                for xx in range(x, x + w):
                    new[yy * 480 + xx] = rnd.randrange(2)
            m, frame = self.full(L, bytes(old))
            _, want = self.full(L, bytes(new))
            r = PRect()
            self.assertEqual(L.ml_region_from_scene(x, y, w, h, ctypes.byref(r)), 0)
            L.ml_idx_to_panel_region(bytes(new), m, ctypes.byref(r), frame)    # 只改舊面板緩衝裡這一塊
            self.assertEqual(frame.raw, want.raw)

    def test_a_whole_panel_region_equals_a_full_conversion(self):
        L = lib()
        rnd = random.Random(3)
        idx = bytes(rnd.randrange(2) for _ in range(480 * 800))
        m, want = self.full(L, idx)
        frame = ctypes.create_string_buffer(b"\x00" * 48000, 48000)
        r = PRect()
        L.ml_region_from_scene(0, 0, 480, 800, ctypes.byref(r))
        L.ml_idx_to_panel_region(idx, m, ctypes.byref(r), frame)
        self.assertEqual(frame.raw, want.raw)

    def test_gather_cuts_the_window_rows_out_of_the_frame_in_row_order(self):
        L = lib()
        rnd = random.Random(8)
        frame = bytes(rnd.randrange(256) for _ in range(48000))
        r = PRect(16, 100, 40, 7)
        out = ctypes.create_string_buffer(5 * 7)
        L.ml_region_gather(frame, ctypes.byref(r), out)
        want = b"".join(frame[(100 + i) * 100 + 2:(100 + i) * 100 + 7] for i in range(7))
        self.assertEqual(out.raw, want)

    def test_the_ram_window_puts_every_window_row_where_the_full_frame_puts_it(self):
        """控制器模型：資料進入模式 XY_INC_Y_DEC，Y 位址計數器從 RAMY 起點開始每列減一。整頁寫入時第 r 列在 RAM y＝479－r；
        視窗寫入的第 i 列（面板第 y0+i 列）必須落在同一個 RAM y，局部刷新才不會把畫面上下顛倒。"""
        L = lib()
        for (x, y, w, h) in ((0, 0, 800, 480), (8, 100, 16, 50), (792, 0, 8, 1), (0, 479, 8, 1), (400, 200, 64, 100)):
            ramx, ramy, xc, yc = (ctypes.create_string_buffer(n) for n in (4, 4, 2, 2))
            L.ml_epd_ram_area(x, y, w, h, ramx, ramy, xc, yc)
            ys = ramy.raw[0] | (ramy.raw[1] << 8)
            ye = ramy.raw[2] | (ramy.raw[3] << 8)
            self.assertEqual(ys, yc.raw[0] | (yc.raw[1] << 8))                  # 起點＝Y 計數器初值
            self.assertEqual(ys - ye + 1, h)
            for i in range(h):
                self.assertEqual(ys - i, 479 - (y + i), (x, y, w, h, i))
            self.assertEqual((ramx.raw[0] | (ramx.raw[1] << 8), ramx.raw[2] | (ramx.raw[3] << 8)), (x, x + w - 1))


class Buttons(unittest.TestCase):
    def feed(self, L, k, script):
        """script：[(t_ms, pressed)]；回傳 [(t_ms, 事件碼)]。"""
        out = []
        for t, pressed in script:
            ev = ctypes.create_string_buffer(3)
            n = L.ml_key_step(ctypes.byref(k), pressed, t, ev)
            out += [(t, ev.raw[i]) for i in range(n)]
        return out

    def test_click_is_down_up_click_after_debounce(self):
        L = lib()
        k = Key()
        L.ml_key_init(ctypes.byref(k))
        ev = self.feed(L, k, [(t, 1 if 100 <= t < 300 else 0) for t in range(0, 500, 10)])
        self.assertEqual([c for _, c in ev], [1, 2, 3])
        self.assertEqual(ev[0][0], 130)                              # 30 ms 去彈跳

    def test_a_bounce_shorter_than_the_debounce_is_ignored(self):
        L = lib()
        k = Key()
        L.ml_key_init(ctypes.byref(k))
        self.assertEqual(self.feed(L, k, [(t, 1 if 100 <= t < 120 else 0) for t in range(0, 400, 10)]), [])

    def test_long_press_sends_long_once_and_no_click(self):
        L = lib()
        k = Key()
        L.ml_key_init(ctypes.byref(k))
        ev = self.feed(L, k, [(t, 1 if 100 <= t < 1500 else 0) for t in range(0, 2000, 10)])
        self.assertEqual([c for _, c in ev], [1, 4, 2])
        self.assertEqual(ev[1][0], 130 + 800)


class TouchStream(unittest.TestCase):
    def run_script(self, L, script):
        s = Ts()
        L.ml_ts_init(ctypes.byref(s))
        out = []
        for t, contact, x, y in script:
            e = TsEvent()
            if L.ml_ts_step(ctypes.byref(s), contact, x, y, t, ctypes.byref(e)):
                out.append((e.kind, e.x, e.y))
        return out

    def test_a_short_still_touch_is_down_up_then_tap_at_the_down_position(self):
        L = lib()
        ev = self.run_script(L, [(t, 1 if 100 <= t < 200 else 0, 240, 400) for t in range(0, 400, 10)])
        self.assertEqual(ev, [(2, 240, 400), (4, 240, 400), (1, 240, 400)])

    def test_a_drag_sends_throttled_moves_and_no_tap(self):
        L = lib()
        ev = self.run_script(L, [(t, 1 if 100 <= t < 600 else 0, 100 + (t - 100) // 5, 400) for t in range(0, 800, 10)])
        kinds = [k for k, _, _ in ev]
        self.assertEqual(kinds[0], 2)
        self.assertEqual(kinds[-1], 4)
        self.assertNotIn(1, kinds)
        self.assertTrue(2 <= kinds.count(3) <= 10)                   # 50 ms 節流：500 ms 最多 10 個

    def test_one_missed_read_does_not_split_a_touch(self):
        L = lib()
        ev = self.run_script(L, [(t, 0 if t == 150 else (1 if 100 <= t < 300 else 0), 50, 60) for t in range(0, 500, 10)])
        self.assertEqual([k for k, _, _ in ev].count(2), 1)
        self.assertEqual([k for k, _, _ in ev].count(4), 1)


class FirmwareSources(unittest.TestCase):
    """硬體銜接的原始碼守衛：查證過的事實釘住，舊的（錯的）行為要能讓測試失敗。"""

    def sources(self):
        return [p for p in sorted(BOARD.rglob("*")) if p.is_file() and p.suffix in (".c", ".cc", ".cpp", ".h", ".hpp")]

    def pins(self):
        t = PINS_H.read_text(encoding="utf-8")
        return {m.group(1): int(m.group(2), 0) for m in re.finditer(r"#define (ML_[A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|\d+)u?\b", t)}

    def test_pins_header_equals_the_spec_table(self):
        p = self.pins()
        want = {
            "ML_PIN_EPD_MOSI": 8, "ML_PIN_EPD_SCLK": 14, "ML_PIN_EPD_CS": 45, "ML_PIN_EPD_DC": 13, "ML_PIN_EPD_RST": 18, "ML_PIN_EPD_BUSY": 9,
            "ML_PIN_I2C_SDA": 41, "ML_PIN_I2C_SCL": 42, "ML_PIN_TOUCH_INT": 1, "ML_PIN_EXP_INT": 2,
            "ML_PIN_SD_CLK": 38, "ML_PIN_SD_CMD": 40, "ML_PIN_SD_D0": 39, "ML_PIN_SD_DAT3": 46,
            "ML_PIN_BOOT": 0, "ML_PIN_POWER": 3, "ML_PIN_VIBE": 44,
            "ML_PIN_MODEM_TX": 12, "ML_PIN_MODEM_RX": 11, "ML_PIN_MODEM_MRDY": 21, "ML_PIN_MODEM_SRDY": 5,
            "ML_I2C_ADDR_TCA9555": 0x20, "ML_I2C_ADDR_CST816S": 0x15, "ML_I2C_ADDR_BQ27220": 0x55, "ML_I2C_ADDR_CX25601N": 0x6B,
            "ML_EPD_SPI_HZ": 10000000,
        }
        for k, v in want.items():
            with self.subTest(pin=k):
                self.assertEqual(p.get(k), v)

    def test_expander_bits_and_the_boot_direction_masks_match_the_factory_log(self):
        t = PINS_H.read_text(encoding="utf-8")
        bit = {m.group(1): int(m.group(2)) for m in re.finditer(r"#define (ML_EXP_[A-Z_]+)\s+\(1u << (\d+)\)", t)}
        # 腳名 → io_index（P0.N＝N、P1.N＝8+N），照 tests 裡 EXPANDER 的 p0_0 這種名字
        for name, port in EXPANDER.items():
            n = int(port[1]) * 8 + int(port[3])
            macro = "ML_EXP_" + {"VOL_DOWN": "VOL_DOWN", "VOL_UP": "VOL_UP"}.get(name, name)
            with self.subTest(pin=name):
                self.assertEqual(bit[macro], n)
        out_mask = sum(1 << bit["ML_EXP_" + n] for n in ()) if False else sum(1 << bit[m] for m in (
            "ML_EXP_USB_MUX_SEL", "ML_EXP_PA_SWITCH", "ML_EXP_PA", "ML_EXP_SCREEN_SOCKET_PWR", "ML_EXP_MAIN_PWR", "ML_EXP_TOUCH_RST", "ML_EXP_PWR_KEY_PULSE"))
        in_mask = sum(1 << bit[m] for m in ("ML_EXP_VOL_DOWN", "ML_EXP_VOL_UP", "ML_EXP_ACCEL_INT"))
        self.assertEqual((out_mask, in_mask), (0x0A73, 0x1180))       # [DEV] 開機 log：TCA9555 ready addr=0x20 out=0x0a73 in=0x1180
        self.assertEqual(self.pins()["ML_EXP_OUT_MASK"], 0x0A73)
        self.assertEqual(self.pins()["ML_EXP_IN_MASK"], 0x1180)

    def test_usb_mux_is_high_in_the_first_expander_write_and_before_any_error_return(self):
        """Review Focus 1：任何開機路徑（含 init 失敗提早返回）都必須先把 USB_MUX_SEL 設高。"""
        c = code(BOARD / "board_power.cpp")
        body = c[c.index("bool power_init() {"):]
        body = body[:body.index("\n}\n")]
        first_return = body.index("return")
        self.assertLess(body.index("tca_begin("), first_return)          # 第一個 TCA9555 寫入（tca_begin 內）早於任何 return
        self.assertEqual(body.count("return"), 1)                        # 只有最後那一個 return：沒有失敗提早返回
        self.assertLess(body.index("i2c_open()"), body.index("tca_begin("))
        # tca_begin 用的輸出鎖存初值：USB_MUX_SEL、MAIN_PWR、SCREEN_SOCKET_PWR 高，PA、PA_SWITCH 低
        m = re.search(r"kTcaOutInit\s*=\s*static_cast<uint16_t>\((.*?)\);", c, re.S)
        self.assertIsNotNone(m)
        t = PINS_H.read_text(encoding="utf-8")
        bit = {mm.group(1): 1 << int(mm.group(2)) for mm in re.finditer(r"#define (ML_EXP_[A-Z_]+)\s+\(1u << (\d+)\)", t)}
        val = eval(m.group(1).replace("u", "").replace("ML_EXP_OUT_MASK", "0x0A73"), {}, bit)
        for name in ("ML_EXP_USB_MUX_SEL", "ML_EXP_MAIN_PWR", "ML_EXP_SCREEN_SOCKET_PWR", "ML_EXP_TOUCH_RST", "ML_EXP_PWR_KEY_PULSE"):
            self.assertTrue(val & bit[name], name)
        for name in ("ML_EXP_PA", "ML_EXP_PA_SWITCH"):
            self.assertFalse(val & bit[name], name)
        # 失敗重試也用同一個初值（原廠：重建匯流排後再試一次）
        self.assertEqual(body.count("tca_begin(i2c_bus(), kTcaOutInit, kTcaDirInit)"), 2)
        # 之後照原廠順序：MAIN_PWR → SCREEN_SOCKET_PWR → PA_SWITCH 低 → PA 低 → PWR_KEY 高 → USB_MUX 高 → 觸控上電複位
        seq = ["tca_set(ML_EXP_MAIN_PWR, true)", "tca_set(ML_EXP_SCREEN_SOCKET_PWR, true)", "tca_set(ML_EXP_PA_SWITCH, false)", "tca_set(ML_EXP_PA, false)",
               "tca_set(ML_EXP_PWR_KEY_PULSE, true)", "tca_set(ML_EXP_USB_MUX_SEL, true)", "touch_reset_power_on()"]
        idx = [body.index(s) for s in seq]
        self.assertEqual(idx, sorted(idx))

    def test_the_expander_driver_writes_the_output_latch_before_the_direction_register(self):
        c = code(BOARD / "tca9555.cpp")
        self.assertRegex(c, r"kRegInput = 0x00")
        self.assertRegex(c, r"kRegOutput = 0x02")
        self.assertRegex(c, r"kRegDirection = 0x06")
        self.assertIn("kSpeedHz = 400000", c)
        begin = c[c.index("bool tca_begin"):c.index("bool tca_ready")]
        self.assertLess(begin.index("write_reg16(kRegOutput"), begin.index("write_reg16(kRegDirection"))
        self.assertIn("kAttempts = 10", c)
        self.assertIn("i2c_master_bus_reset", begin)
        self.assertIn("i2c_master_probe", begin)
        self.assertRegex(c, r"kProbeTimeoutMs = 100")
        self.assertRegex(c, r"kCacheMs = 20")
        self.assertRegex(c, r"kBackoffMs = 200")

    def test_every_i2c_transfer_has_a_finite_timeout_and_failures_feed_the_bus_recovery(self):
        for p in self.sources():
            c = code(p)
            for m in re.finditer(r"i2c_master_(?:transmit|transmit_receive|receive|probe)\(", c):
                call = c[m.start():c.index(";", m.start())]
                with self.subTest(file=p.name, call=call[:60]):
                    self.assertNotIn("portMAX_DELAY", call)
                    self.assertNotRegex(call, r",\s*-1\s*\)")
        i = code(BOARD / "board_i2c.cpp")
        self.assertIn("i2c_master_bus_reset", i)
        self.assertIn("kI2cRecoverAfter", i)
        self.assertIn("recover_pins", i)            # 建匯流排之前先把粘住的 SDA 放開（原廠 MetalioI2cBus_RecoverPins）
        self.assertIn("i < 9", i)

    def test_no_driver_aborts_or_restarts_when_a_chip_does_not_answer(self):
        for p in self.sources():
            c = code(p)
            for bad in ("ESP_ERROR_CHECK", "abort(", "esp_restart", "assert("):
                with self.subTest(file=p.name, bad=bad):
                    self.assertNotIn(bad, c)

    def test_absent_peripherals_are_not_declared_and_do_not_stop_the_boot(self):
        t = code(BOARD / "board_touch.cpp")
        init = t[t.index("bool touch_init()"):t.index("bool touch_present()")]
        self.assertEqual(init.count("return false;"), 6)             # 沒匯流排、probe 失敗、建 device 失敗、讀 ID 失敗、佇列失敗、觸控 task 起不來：都是 false，不當機
        self.assertIn("g_present = true", init)
        self.assertLess(init.index("ID read failed"), init.index("g_present = true"))   # 讀不到 ID 就到不了「present」
        a = code(IDF / "main" / "app_main.cpp")
        self.assertIn("plat.poll_touch = board::touch_present() ? p_touch : nullptr", a)   # 觸控 IC 讀不到就不登記 poll_touch
        for cap_id, need in (("touch", "touch_present"), ("vol_up", "expander_present"), ("battery", "gauge_present")):
            self.assertRegex(a, r"%s[^;]*\n?[^;]*%s|%s[^;]*%s" % (cap_id, need, need, cap_id))
        # 能力缺席時 board 描述裡拿掉：建 g_board 的過程
        self.assertIn("g_board.ncaps = n", a)
        # 分層：主程式與板子層對 SD、4G 沒有任何初始化（原廠有，這一波不用；腳位只是不動）
        self.assertNotIn("sdmmc", a.lower())
        self.assertNotIn("uart_driver_install", a)

    def test_the_boot_order_is_the_factory_order(self):
        a = code(IDF / "main" / "app_main.cpp")
        body = a[a.index("void app_main(void)"):]
        order = [body.index(s) for s in ("ew_compat_init()", "board::power_init()", "board::display_init()", "board::touch_init()", "board::keys_init()", "board::vibe_pulse(0)", "build_board()", "draw_testcard()")]
        self.assertEqual(order, sorted(order))
        self.assertIn("cfg.battery_mode = 1", body)
        self.assertIn("cfg.touch_calibration = 0", body)             # 觸控座標原樣發布（原廠 portrait＝晶片原生座標）

    def test_touch_uses_the_factory_chip_flow(self):
        t = code(BOARD / "board_touch.cpp")
        self.assertIn("kRegData = 0x02", t)
        self.assertIn("kRegId = 0xA7", t)
        self.assertIn("kSpeedHz = 400000", t)
        self.assertIn("kProbeMs = 200", t)
        self.assertIn('IC id', t)
        self.assertNotIn("swap", t.lower().replace("_swap", ""))     # 原廠 swap_xy／mirror 都是 0：座標不轉、不鏡射
        self.assertNotIn("mirror", t.lower())

    def test_power_path_follows_the_factory_for_sd_charger_and_vibration(self):
        c = code(BOARD / "board_power.cpp")
        self.assertIn("ML_PIN_SD_DAT3", c)
        self.assertIn("GPIO_PULLUP_ENABLE", c[c.index("dat3"):])      # DAT3 內部上拉保持高
        self.assertIn("kVibeDefaultMs = 35", c)
        self.assertIn("charger_init(i2c_bus(), CONFIG_METALIO_CHARGE_ICHG_MA)", c)
        ch = code(BOARD / "charger.cpp")
        self.assertIn("kVregMv = 4400", ch)
        self.assertIn("kUvBatfetShutdownMv = 3100", ch)
        self.assertIn("update_bits(REG_CHG_TMR, 0x01, 6, 0)", ch)    # 關 D+/D- 自動識別
        self.assertIn("update_bits(REG_CHG_CTRL1, 0x03, 0, 0)", ch)  # 關看門狗
        self.assertIn("update_bits(REG_ITERM_LO, 0x1F, 3, 0x06)", ch)  # ITERM 60 mA
        self.assertIn("write_byte(0x86, 0x06)", ch)                  # 廠商私有序列
        self.assertIn("write_byte(0x3A, 0x10)", ch)
        self.assertIn("write_byte(0x46, 0x20)", ch)
        k = (IDF / "main" / "Kconfig.projbuild").read_text(encoding="utf-8")
        self.assertRegex(k, r"config METALIO_CHARGE_ICHG_MA\s+int[^\n]*\n\s+default 1000\s+range 500 1000")

    def test_the_partition_table_is_exactly_the_plan(self):
        rows = []
        for line in (IDF / "partitions.csv").read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip()
            if line:
                n, t, st, off, size = [x.strip() for x in line.rstrip(",").split(",")]
                rows.append((n, t, st, int(off, 16), int(size, 16)))
        self.assertEqual(rows, PART_TABLE)
        # 沒有重疊、都在 16MB 內、factory 在 0x20000（otadata 空白時 ROM bootloader 開 factory）
        end = 0
        for n, t, st, off, size in sorted(rows, key=lambda r: r[3]):
            self.assertGreaterEqual(off, end, n)
            end = off + size
        self.assertLessEqual(end, 16 * 1024 * 1024)
        self.assertEqual(dict((r[0], r[3]) for r in rows)["factory"], 0x20000)
        self.assertGreaterEqual(0x78000 // 5, 48000 + 16)            # fbstore 每槽放得下 480×800×1bpp＋標頭
        self.assertIn("CONFIG_PARTITION_TABLE_CUSTOM_FILENAME=\"partitions.csv\"", (IDF / "sdkconfig.defaults").read_text())

    def test_sdkconfig_matches_the_chip_and_the_factory_firmware(self):
        s = (IDF / "sdkconfig.defaults").read_text(encoding="utf-8")
        for line in ("CONFIG_ESPTOOLPY_FLASHSIZE_16MB=y", "CONFIG_ESPTOOLPY_FLASHMODE_QIO=y", "CONFIG_ESPTOOLPY_FLASHFREQ_80M=y", "CONFIG_SPIRAM=y",
                     "CONFIG_SPIRAM_MODE_OCT=y", "CONFIG_SPIRAM_SPEED_80M=y", "CONFIG_SPIRAM_SIZE_8MB=y", "CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y",
                     "CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y", "CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ_240=y"):
            self.assertIn(line, s.splitlines(), line)

    def test_node_limits_hold_the_boards_declarations_and_every_unit_sees_them(self):
        lim = (IDF / "node_limits.h").read_text(encoding="utf-8")
        v = {m.group(1): int(m.group(2)) for m in re.finditer(r"#define (NODE_\w+) (\d+)", lim)}
        spec = [c for c in toml_board()["capability"] if c["kind"] == "display.scene"][0]["spec"]
        self.assertEqual(v["NODE_FB_MAX"], spec["width"] * spec["height"])
        self.assertGreaterEqual(v["NODE_MAX_ELEMENTS"], spec["max_elements"])
        self.assertGreaterEqual(v["NODE_RPC_MAX"], spec["max_mask_bytes"] + 8192)
        cm = (IDF / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("-include${CMAKE_CURRENT_LIST_DIR}/node_limits.h", cm)
        self.assertIn("firmware/idf/common", cm)

    def test_source_md_credits_every_file_taken_from_the_factory_firmware_and_lists_the_deviations(self):
        t = (BOARD / "SOURCE.md").read_text(encoding="utf-8")
        self.assertIn("d12f481f4a42420634bb56a928f3959a977367d4", t)
        for name in ("esp_lcd_panel_ssd1677.c", "esp_lcd_ssd1677_commands.h", "epd_lut_fastupdate.h", "epd_lut_partial.h", "metalio_epd.cc", "metalio_touch.c",
                     "metalio_io_expander.cc", "metalio_i2c_bus.cc", "IOExpander.hpp", "bq27220_gauge.cc", "cx25601n.cc", "metalio_vibe.cc",
                     "metalio_board_periph.cc", "lv_adapter_display.cc", "display_orient.cc", "config.h"):
            self.assertIn(name, t, name)
        for sha in LUT_SHA256.values():
            self.assertIn(sha, t)
        self.assertIn("MIT", t)
        self.assertIn("Apache-2.0", t)                                 # SSD1677 檔頭寫 Apache-2.0，倉庫 LICENSE 是 MIT：照實記錄
        self.assertRegex(t, r"(?m)^## 和原廠不同的地方")
        self.assertRegex(t, r"(?m)^## 還沒在真機驗過")
        self.assertGreaterEqual(len(re.findall(r"(?m)^\| \d+ \|", t)), 12)   # 偏差表至少 12 項（原廠怎麼做／我們改成什麼／為什麼）


class EpdPolicyWiring(unittest.TestCase):
    """核心的刷新決策接到板子、上機量測的程式結構（原始碼守衛）。"""

    MAIN = IDF / "main"

    def test_the_node_present_hands_fast_and_the_owner_to_the_board_and_the_shutdown_screen_is_a_standby_refresh(self):
        a = code(self.MAIN / "app_main.cpp")
        present = a[a.index("int p_present_ex"):a.index("int p_get")]
        self.assertIn("p.fast = info->fast != 0", present)
        self.assertIn("p.owner = board::kOwnerNode", present)
        self.assertIn("p.standby = true", code(self.MAIN / "power_main.cpp"))

    def test_the_board_only_trusts_a_partial_rect_from_the_owner_that_drew_the_previous_picture(self):
        b = code(BOARD / "board_display.cpp")
        self.assertIn("p->owner != 0 && p->owner == g_shadow_owner", b)
        self.assertIn("g_shadow_owner = p != nullptr ? p->owner : 0", b)          # 成功之後記下是誰畫的
        self.assertGreaterEqual(b.count("g_shadow_owner = 0"), 3)                  # 重新初始化、失敗、灰階之後都不信
        self.assertIn("rect_trusted && ml_region_from_scene", b)

    def test_the_benchmark_is_off_by_default_outside_the_rescue_image_and_logs_the_documented_tag(self):
        k = (self.MAIN / "Kconfig.projbuild").read_text(encoding="utf-8")
        self.assertRegex(k, r"config EW_EPD_BENCH\n\s+bool[^\n]*\n\s+default n")
        cm = (self.MAIN / "CMakeLists.txt").read_text(encoding="utf-8")
        rescue = cm[cm.index("if(CONFIG_EW_RESCUE_IMAGE)"):cm.index("else()")]
        self.assertNotIn("epd_bench", rescue)                                      # 救援映像不帶
        self.assertIn("epd_bench.cpp", cm[cm.index("else()"):])
        a = (self.MAIN / "app_main.cpp").read_text(encoding="utf-8")
        self.assertEqual(a.count("#if CONFIG_EW_EPD_BENCH && !CONFIG_EW_RESCUE_IMAGE"), 2)
        b = code(self.MAIN / "epd_bench.cpp")
        self.assertIn('kTag = "epd_bench"', b)
        for item in ("full", "fast_full", "standby_full", "partial_whole", "partial_line", "partial_quarter", "partial_half", "gray", "ghost_partial", "ghost_fast_full"):
            self.assertIn(item, b, item)
        self.assertIn("send_ms=%u busy_ms=%u prep_ms=%u", b)
        self.assertIn("board::kOwnerBench", b)

    def test_nothing_outside_the_board_layer_talks_to_the_panel_driver(self):
        for name in ("app_main.cpp", "power_main.cpp", "epd_bench.cpp"):
            self.assertNotIn("ssd1677", code(self.MAIN / name), name)


class PlatformIntegration(unittest.TestCase):
    def test_the_device_gets_its_own_board_header_from_the_toml(self):
        from cli import device
        self.assertEqual(device.board_info("metalio")[1]["board"], "metalio-e-ink4")
        a = code(IDF / "main" / "app_main.cpp")
        self.assertIn('#include "board_metalio.h"', a)               # gen_board.py 產生的 board_<key>.h


if __name__ == "__main__":
    unittest.main()
