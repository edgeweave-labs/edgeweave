"""Metalio E-Ink 4 基本電源（一）的守衛（計畫 2026-11-24-metalio-wave2.md Task 4）：觸控中斷、電源鍵、light sleep、VBUS、RTC 與 sys.clock。

韌體在主機上跑不了，所以：純邏輯（電源鍵狀態機、I2C 重試規則、light sleep 的喚醒來源、閒置→待機→light sleep 的決定）編成 .so 用 ctypes 驗；
接線與順序（關機序列、喚醒腳、觸控中斷、VBUS 暫存器）用原始碼釘住，並對照原廠 [CZ]（SOURCE.md 逐條記錄偏差）。
"""
import ctypes
import json
import re
import subprocess
import time
import unittest
from pathlib import Path

import contract
from contract import cbor
from hub.client import Client
from sim import clock as sim_clock
from sim.node import SimNode
from tests.support import ROOT, build
from tests.support_async import TOKEN, asynctest

IDF = ROOT / "firmware" / "idf" / "metalio"
BOARD = IDF / "components" / "metalio_board"
MAIN = IDF / "main"


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def code(path):
    return strip_comments(Path(path).read_text(encoding="utf-8"))


def func_body(text, signature):
    """原始碼裡 `signature` 之後那個函式的大括號內文（含括號）。"""
    i = text.index(signature)
    j = text.index("{", i)
    depth = 0
    for k in range(j, len(text)):
        if text[k] == "{":
            depth += 1
        elif text[k] == "}":
            depth -= 1
            if depth == 0:
                return text[j:k + 1]
    raise AssertionError("沒有配對的大括號：" + signature)


class Key(ctypes.Structure):
    _fields_ = [("stable", ctypes.c_uint8), ("cand", ctypes.c_uint8), ("long_sent", ctypes.c_uint8),
                ("cand_ms", ctypes.c_uint32), ("down_ms", ctypes.c_uint32)]


class PwrKey(ctypes.Structure):
    _fields_ = [("k", Key), ("suppress", ctypes.c_uint8), ("swallow", ctypes.c_uint8)]


def logic():
    L = ctypes.CDLL(str(build("build/libmetalio_logic.so")))
    L.ml_i2c_should_retry.restype = ctypes.c_int
    L.ml_i2c_should_retry.argtypes = [ctypes.c_int, ctypes.c_uint]
    L.ml_ls_plan.restype = ctypes.c_int
    L.ml_ls_plan.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
    L.ml_pwrkey_init.argtypes = [ctypes.POINTER(PwrKey), ctypes.c_int]
    L.ml_pwrkey_wake.argtypes = [ctypes.POINTER(PwrKey), ctypes.c_int]
    L.ml_pwrkey_step.restype = ctypes.c_int
    L.ml_pwrkey_step.argtypes = [ctypes.POINTER(PwrKey), ctypes.c_int, ctypes.c_uint32, ctypes.c_char_p]
    return L


EV = {1: "down", 2: "up", 3: "click", 4: "long"}


def run_pwrkey(L, held_at_boot, script, wake_at=None, wake_held=1):
    """script：[(時間 ms, 按著嗎)]；回傳 [(時間, 事件名)]。"""
    p = PwrKey()
    L.ml_pwrkey_init(ctypes.byref(p), held_at_boot)
    out = []
    for t, pressed in script:
        if wake_at is not None and t == wake_at:
            L.ml_pwrkey_wake(ctypes.byref(p), wake_held)
        buf = ctypes.create_string_buffer(3)
        n = L.ml_pwrkey_step(ctypes.byref(p), pressed, t, buf)
        for i in range(n):
            out.append((t, EV[buf.raw[i]]))
    return out


def held(t0, t1):
    return lambda t: 1 if t0 <= t < t1 else 0


class I2cTimeoutPolicy(unittest.TestCase):
    """協調者的真機資料（v0.2.0）：OTA 寫 flash 時電量計讀取逾時一次，下一次就好。見 SOURCE.md 偏差 21。"""

    def test_only_a_timeout_is_retried_and_only_once(self):
        L = logic()
        self.assertEqual(L.ml_i2c_should_retry(1, 1), 1)         # 第一次逾時：重試
        self.assertEqual(L.ml_i2c_should_retry(1, 2), 0)         # 重試也逾時：放棄（呼叫端記一次失敗）
        self.assertEqual(L.ml_i2c_should_retry(0, 1), 0)         # NACK、其他錯誤：不重試（晶片睡著或不在，重試沒用）

    def test_gauge_read_retries_a_timeout_and_logs_only_the_final_failure(self):
        c = code(BOARD / "board_power.cpp")
        body = func_body(c, "bool gauge_read_u16(")
        self.assertIn("ml_i2c_should_retry(", body)
        self.assertIn("ESP_ERR_TIMEOUT", body)
        self.assertRegex(body, r"for \(unsigned attempt = 1;")           # 有上界的迴圈，不是 while (1)
        self.assertNotIn("portMAX_DELAY", body.replace("xSemaphoreTake(g_gauge_lock, portMAX_DELAY)", ""))
        # 逾時＝50 ms（和原廠 bq27220_gauge.cc kI2cTimeoutMs 同值），整次讀取最多 (1+重試) × 50 ms
        self.assertRegex(c, r"kGaugeTimeoutMs = 50;")

    def test_source_md_records_the_timeout_conclusion(self):
        t = (BOARD / "SOURCE.md").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"\| 21 \|", t))
        row = t[t.index("| 21 |"):].splitlines()[0]
        for needle in ("逾時", "重試", "flash", "50 ms"):
            self.assertIn(needle, row)


class PowerKeyStateMachine(unittest.TestCase):
    def test_short_press_is_down_up_click(self):
        ev = run_pwrkey(logic(), 0, [(t, held(100, 400)(t)) for t in range(0, 800, 10)])
        self.assertEqual([e for _, e in ev], ["down", "up", "click"])

    def test_long_press_fires_at_three_seconds_without_waiting_for_the_release(self):
        ev = run_pwrkey(logic(), 0, [(t, held(100, 6000)(t)) for t in range(0, 7000, 10)])
        names = [e for _, e in ev]
        self.assertEqual(names, ["down", "long", "up"])
        self.assertEqual(ev[1][0] - ev[0][0], 3000)                    # [CZ] kPowerLongPressMs
        self.assertLess(ev[1][0], 6000)                                 # 按住到達就發，不等放開

    def test_press_held_at_boot_is_ignored_until_released_and_the_release_is_not_a_click(self):
        # 計畫的檢查重點 5：開機那一下的按住照原廠（metalio_buttons.cc:67,115-121）忽略到放開為止
        ev = run_pwrkey(logic(), 1, [(t, held(0, 5000)(t)) for t in range(0, 6000, 10)])
        self.assertEqual(ev, [])                                        # 連 3 秒的 long 都不發
        # 放開之後第一次真正的按壓照常
        ev = run_pwrkey(logic(), 1, [(t, 1 if t < 500 or 1000 <= t < 1300 else 0) for t in range(0, 2000, 10)])
        self.assertEqual([e for _, e in ev], ["down", "up", "click"])
        self.assertGreaterEqual(ev[0][0], 1000)

    def test_wake_press_swallows_the_click_but_keeps_long(self):
        L = logic()
        # 短按叫醒：按下時醒來還按著（held_now＝1）→ 這一次的 click 吞掉
        ev = run_pwrkey(L, 0, [(t, held(0, 300)(t)) for t in range(0, 1000, 10)], wake_at=0, wake_held=1)
        self.assertNotIn("click", [e for _, e in ev])
        # 吞過一次之後，下一次短按的 click 照常
        ev = run_pwrkey(L, 0, [(t, 1 if t < 300 or 600 <= t < 900 else 0) for t in range(0, 1500, 10)], wake_at=0, wake_held=1)
        self.assertEqual([e for _, e in ev].count("click"), 1)
        # 叫醒後繼續按住 3 秒＝待機中長按關機，long 照發
        ev = run_pwrkey(L, 0, [(t, held(0, 4000)(t)) for t in range(0, 5000, 10)], wake_at=0, wake_held=1)
        self.assertIn("long", [e for _, e in ev])

    def test_wake_flag_does_not_swallow_a_later_click_when_the_key_was_already_up(self):
        # 醒來時電源鍵已經放開（held_now＝0）：沒有東西要吞
        ev = run_pwrkey(logic(), 0, [(t, held(500, 800)(t)) for t in range(0, 1500, 10)], wake_at=0, wake_held=0)
        self.assertIn("click", [e for _, e in ev])
        # 醒來時讀到按著、但其實是一次比去彈跳還短的雜訊：旗標要自己解除，不能吃掉之後真正的 click
        ev = run_pwrkey(logic(), 0, [(t, 1 if t < 20 or 500 <= t < 800 else 0) for t in range(0, 1500, 10)], wake_at=0, wake_held=1)
        self.assertIn("click", [e for _, e in ev])


class LightSleepWakePlan(unittest.TestCase):
    def plan(self, want, low):
        en, st = ctypes.c_uint32(), ctypes.c_uint32()
        r = logic().ml_ls_plan(want, low, ctypes.byref(en), ctypes.byref(st))
        return r, en.value, st.value

    ALL = 1 | 2 | 4 | 8

    def test_all_four_sources_when_nothing_is_low(self):
        self.assertEqual(self.plan(self.ALL, 0), (0, self.ALL, 0))

    def test_a_held_power_or_side_key_means_do_not_sleep(self):
        self.assertEqual(self.plan(self.ALL, 1)[0], 1)
        self.assertEqual(self.plan(self.ALL, 8)[0], 1)

    def test_a_stuck_touch_or_expander_interrupt_is_left_out_not_slept_on(self):
        r, en, st = self.plan(self.ALL, 2 | 4)          # 兩條 INT 都卡在低電位（TCA9555 的 ACCEL_INT 沒初始化、觸控 INT 的行為待真機確認）
        self.assertEqual((r, en, st), (0, 1 | 8, 2 | 4))
        r, en, st = self.plan(self.ALL, 4)
        self.assertEqual((r, en, st), (0, 1 | 2 | 8, 4))


class PowerInput(ctypes.Structure):
    _fields_ = [("idle_ms", ctypes.c_uint32), ("since_wake_ms", ctypes.c_uint32), ("standby_min", ctypes.c_uint32),
                ("on_usb", ctypes.c_int), ("ota_active", ctypes.c_int), ("keep_awake", ctypes.c_int),
                ("in_standby", ctypes.c_int), ("power_click", ctypes.c_int)]


class PowerDecision(ctypes.Structure):
    _fields_ = [("action", ctypes.c_int), ("timer_s", ctypes.c_uint32)]


STAY, ENTER_STANDBY, LIGHT_SLEEP = 0, 1, 2
NEVER = 0xFFFFFFFF


def policy(**kw):
    L = ctypes.CDLL(str(build("build/libew_power.so")))
    L.ew_power_next.restype = PowerDecision
    L.ew_power_next.argtypes = [ctypes.POINTER(PowerInput)]
    base = dict(idle_ms=0, since_wake_ms=NEVER, standby_min=0, on_usb=0, ota_active=0, keep_awake=0, in_standby=0, power_click=0)
    base.update(kw)
    d = L.ew_power_next(ctypes.byref(PowerInput(**base)))
    return d.action, d.timer_s


MIN = 60000


class PowerPolicy(unittest.TestCase):
    def test_idle_enters_standby_after_n_minutes(self):
        self.assertEqual(policy(idle_ms=3 * MIN - 1)[0], STAY)                      # 預設 3 分鐘
        self.assertEqual(policy(idle_ms=3 * MIN)[0], ENTER_STANDBY)
        self.assertEqual(policy(idle_ms=1 * MIN - 1, standby_min=1)[0], STAY)       # 設定值 1／10 分鐘
        self.assertEqual(policy(idle_ms=1 * MIN, standby_min=1)[0], ENTER_STANDBY)
        self.assertEqual(policy(idle_ms=9 * MIN, standby_min=10)[0], STAY)
        self.assertEqual(policy(idle_ms=10 * MIN, standby_min=10)[0], ENTER_STANDBY)
        self.assertEqual(policy(idle_ms=121 * MIN, standby_min=100000)[0], ENTER_STANDBY)   # 離譜的設定值被夾住，不是永遠不待機

    def test_standby_then_light_sleep_on_battery(self):
        self.assertEqual(policy(in_standby=1, idle_ms=4 * MIN), (LIGHT_SLEEP, 600))

    def test_usb_never_light_sleeps(self):
        for idle in (0, 3 * MIN, 600 * MIN):
            self.assertEqual(policy(in_standby=1, on_usb=1, idle_ms=idle)[0], STAY)
        self.assertEqual(policy(on_usb=1, idle_ms=3 * MIN)[0], ENTER_STANDBY)       # USB 接著照樣換待機畫面，只是不睡

    def test_ota_blocks_sleep_and_standby(self):
        self.assertEqual(policy(ota_active=1, idle_ms=99 * MIN)[0], STAY)
        self.assertEqual(policy(ota_active=1, in_standby=1, idle_ms=99 * MIN)[0], STAY)
        self.assertEqual(policy(ota_active=1, power_click=1)[0], STAY)              # 原廠：OTA 中電源鍵短按被擋（boot_key_handler.cc）

    def test_keep_awake_blocks_sleep_and_standby(self):
        self.assertEqual(policy(keep_awake=1, idle_ms=99 * MIN)[0], STAY)
        self.assertEqual(policy(keep_awake=1, in_standby=1)[0], STAY)

    def test_power_click_enters_standby_now(self):
        self.assertEqual(policy(power_click=1, idle_ms=0)[0], ENTER_STANDBY)        # 原廠 boot_key_handler.cc:176

    def test_standby_timer_is_ten_minutes(self):
        self.assertEqual(policy(in_standby=1)[1], 600)

    def test_just_woken_stays_awake_for_the_grace_then_sleeps_again(self):
        self.assertEqual(policy(in_standby=1, since_wake_ms=0)[0], STAY)
        self.assertEqual(policy(in_standby=1, since_wake_ms=19999)[0], STAY)
        self.assertEqual(policy(in_standby=1, since_wake_ms=20000)[0], LIGHT_SLEEP)

    def test_the_policy_source_is_portable_and_pure(self):
        for name in ("power_policy.c", "power_policy.h"):
            c = code(ROOT / "firmware" / "ew_system" / name)
            for bad in (r"esp_", r"freertos", r"FreeRTOS", r"molt", r"driver/", r"\bgpio_", r"#include\s+<(?!stdint)"):
                self.assertIsNone(re.search(bad, c), (name, bad))
            self.assertIsNone(re.search(r"(?m)^static\s+(?!const)[^(]*;", c), name)   # 沒有可變的檔案層級狀態：輸入全由呼叫端給


CLOCK_FIELDS = ["epoch", "tz_offset_min", "y", "mo", "d", "h", "mi", "s", "wday", "source"]


def clock_run(mode):
    exe = build("build/fw/node-clock-test")
    out = subprocess.run([str(exe), mode], capture_output=True, text=True, timeout=20, check=True).stdout
    r = json.loads(out)
    return r["rc"], cbor.loads(bytes.fromhex(r["result"]))


class SysClockContract(unittest.TestCase):
    def test_contract_declares_sys_clock_as_read_only_with_the_planned_fields(self):
        c = contract.load()
        cap = c["capabilities"]["sys.clock"]
        self.assertEqual(cap["permission"], "read")
        self.assertEqual(list(cap["methods"]["now"]["result"]), CLOCK_FIELDS)
        self.assertEqual(cap["methods"]["now"]["args"], {})
        self.assertEqual(c["version"], 0)                                      # contract_version 不動（只是新種類）

    def test_both_boards_declare_it(self):
        for board in ("metalio-e-ink4", "host-services"):
            b = SimNode(board, board, TOKEN).board
            self.assertIn("sys.clock", [d["kind"] for d in b["capability"]], board)

    def test_the_firmware_generator_knows_the_method(self):
        t = (ROOT / "firmware" / "tools" / "gen_board.py").read_text(encoding="utf-8")
        self.assertRegex(t, r'"sys\.clock": \["now"\]')


class DeviceClock(unittest.TestCase):
    """node_core 的 sys.clock.now（經 node_local_call）：形狀符合契約，沒有時間或讀失敗不當機。"""

    def test_reply_has_exactly_the_contract_fields(self):
        rc, res = clock_run("fixed")
        self.assertEqual(rc, 0)
        self.assertEqual(list(res), CLOCK_FIELDS)
        contract.checker().fields(contract.load()["capabilities"]["sys.clock"]["methods"]["now"]["result"], res, "result")
        self.assertEqual((res["y"], res["mo"], res["d"], res["h"], res["mi"], res["s"], res["wday"]), (2026, 11, 24, 3, 4, 5, 2))
        self.assertEqual((res["tz_offset_min"], res["source"]), (480, "rtc"))
        self.assertEqual(res["epoch"], sim_clock.fields(res["epoch"], 480)["epoch"])
        self.assertEqual(sim_clock.fields(res["epoch"], 480), dict(res, source="host"))    # Hub 與裝置換算出同一組欄位

    def test_no_trusted_time_is_source_none_with_zeros(self):
        rc, res = clock_run("none")
        self.assertEqual(res["source"], "none")
        self.assertEqual([res[k] for k in CLOCK_FIELDS[:9]], [0] * 9)

    def test_failure_and_missing_hook_are_error_replies_not_crashes(self):
        for mode, word in (("fail", "clock_failed"), ("nohook", "no_clock")):
            rc, res = clock_run(mode)
            self.assertFalse(res["ok"], mode)
            self.assertTrue(res["error"].startswith(word), mode)


class HubClock(unittest.TestCase):
    def test_fields_for_taipei_time(self):
        f = sim_clock.fields(1795460645, 480)
        self.assertEqual((f["y"], f["mo"], f["d"], f["h"], f["mi"], f["s"], f["wday"]), (2026, 11, 24, 3, 4, 5, 2))
        sunday = sim_clock.fields(1795460645 - 2 * 86400, 480)       # 11-22 是星期日
        self.assertEqual(sunday["wday"], 0)

    @asynctest
    async def test_the_hub_side_provider_answers_with_the_same_fields(self, env):
        n = SimNode("host-services", "host", TOKEN, wall=lambda: 1795460645.7)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        t = Client("tool", "tool", [], TOKEN)
        await t.connect("127.0.0.1", env.hub.port)
        env.clients.append(t)
        await t.watch_directory()
        cap = next(c for c in env.hub.directory.nodes[n.client.node_id]["caps"] if c["kind"] == "sys.clock")
        self.assertEqual(cap["methods"], ["now"])
        r = await t.rpc(n.client.node_id, cap["id"], "now", {})
        self.assertEqual(list(r), CLOCK_FIELDS)
        self.assertEqual((r["epoch"], r["source"]), (1795460645, "host"))
        self.assertEqual(r["tz_offset_min"], time.localtime(1795460645).tm_gmtoff // 60)


if __name__ == "__main__":
    unittest.main()
