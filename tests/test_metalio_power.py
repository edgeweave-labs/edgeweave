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
from tests.support_metalio_shell import metalio_shell
from tests.support_shell import PowerDecision, PowerInput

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

    def test_the_retry_lives_in_one_place_and_every_chip_goes_through_it(self):
        i2c = code(BOARD / "board_i2c.cpp")
        for fn in ("esp_err_t i2c_tx(", "esp_err_t i2c_txrx("):
            body = func_body(i2c, fn)
            self.assertIn("ml_i2c_should_retry(e == ESP_ERR_TIMEOUT, attempt)", body, fn)
            self.assertRegex(body, r"for \(unsigned attempt = 1;;", fn)           # 有上界：should_retry 在第二次之後一定回 0
            self.assertLess(body.index("gate_take("), body.index("i2c_master_transmit"), fn)
            self.assertLess(body.index("gate_give()"), body.index("ml_i2c_should_retry("), fn)   # 重試之間放開閘門，light sleep 可以插進來
        # 其他地方不再各自重試（不然就是第二份規則）
        for p in sorted(BOARD.glob("*.cpp")):
            if p.name != "board_i2c.cpp":
                self.assertNotIn("ml_i2c_should_retry", code(p), p.name)
        gauge = func_body(code(BOARD / "board_power.cpp"), "bool gauge_read_u16(")
        self.assertIn("i2c_note(i2c_txrx(g_gauge", gauge)                          # 只把重試之後的結果報給匯流排恢復計數
        # 逾時＝50 ms（和原廠 bq27220_gauge.cc kI2cTimeoutMs 同值），整次讀取最多 (1＋重試) × 50 ms
        self.assertRegex(code(BOARD / "board_power.cpp"), r"kGaugeTimeoutMs = 50;")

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

    def test_the_panel_busy_line_is_a_wake_source_only_while_it_is_still_high(self):
        BUSY = 32
        self.assertEqual(self.plan(1 | 2 | BUSY, 0), (0, 1 | 2 | BUSY, 0))        # the panel is working: BUSY (low = done) can wake the CPU
        self.assertEqual(self.plan(1 | 2 | BUSY, BUSY), (0, 1 | 2, 0))            # already low: the refresh is done, it is not a source (the caller does not sleep for it)


def power_profile():
    """Metalio 的電源 profile（firmware/ew_system/metalio/metalio_shell.c 的 EW_METALIO_SHELL.power）：政策函式的數字都來自它，沒有寫死在政策裡。"""
    return metalio_shell().power


STAY, ENTER_STANDBY, LIGHT_SLEEP, DEEP_SLEEP, END_SYNC, PAUSE_CLOCK, RESUME_CLOCK, MODEM_SLEEP = 0, 1, 2, 3, 4, 5, 6, 7
SYNC_LIVE, SYNC_15, SYNC_HOURLY = 0, 1, 2
P15, PHOUR = 15 * 60000, 60 * 60000
WAKE_TIMER, WAKE_USER, WAKE_BOOT = 0, 1, 2
NEVER = 0xFFFFFFFF


def policy(**kw):
    L = ctypes.CDLL(str(build("build/libew_power.so")))
    L.ew_power_next.restype = PowerDecision
    L.ew_power_next.argtypes = [ctypes.POINTER(PowerInput)]
    base = dict(idle_ms=0, since_wake_ms=NEVER, standby_min=0, on_usb=0, ota_active=0, keep_awake=0, in_standby=0, wake=0, lock_ready=1, hub_settled=0, screen_busy=0, sync_window=0, lock_redrawn=0, sync_mode=SYNC_15, battery_pct=60, clock_paused=0, ms_to_minute=NEVER, standby_ms=0)
    base.update(kw)
    base.setdefault("profile", ctypes.addressof(power_profile()))
    d = L.ew_power_next(ctypes.byref(PowerInput(**base)))
    return d.action, d.timer_ms


MIN = 60000


def elapsed(now, then):
    L = ctypes.CDLL(str(build("build/libew_power.so")))
    L.ew_power_elapsed_ms.restype = ctypes.c_uint32
    L.ew_power_elapsed_ms.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    return L.ew_power_elapsed_ms(now, then)


class ElapsedNeverNegative(unittest.TestCase):
    """v0.2.6 真機：使用者正在碰螢幕，log 一直出現 `standby enter (idle 4294967 s)`。輸入 task 在 power task 讀完 now 之後才更新時間戳，
    now - last_act 在 uint32 繞成約 0xFFFFFFFF，政策以為閒置了 49 天就立刻進待機。經過的時間一律走 ew_power_elapsed_ms，不會是負的。"""

    def test_normal(self):
        self.assertEqual(elapsed(1000, 400), 600)
        self.assertEqual(elapsed(1000, 1000), 0)
        self.assertEqual(elapsed(180000, 0), 180000)

    def test_timestamp_a_few_ms_newer_than_now_is_zero_not_a_wrap(self):
        for ahead in (1, 3, 250, 100000):
            self.assertEqual(elapsed(5000, 5000 + ahead), 0, ahead)
        self.assertEqual(elapsed(0, 1), 0)

    def test_wrap_around_of_the_32_bit_clock_still_counts(self):
        self.assertEqual(elapsed(10, 0xFFFFFFF0), 26)             # now 已越過 2^32，then 在繞回之前
        self.assertEqual(elapsed(0, 0xFFFFFFFF), 1)
        self.assertEqual(elapsed(5, 0xFFFFFFFE), 7)

    def test_the_race_no_longer_reaches_the_policy(self):
        self.assertEqual(policy(idle_ms=elapsed(5000, 5003))[0], STAY)        # 修之前這裡的 idle_ms 是 0xFFFFFFFD → ENTER_STANDBY
        self.assertEqual(policy(idle_ms=(5000 - 5003) & 0xFFFFFFFF)[0], ENTER_STANDBY)   # 確認舊行為真的會踢進待機（測試能抓到退化）

    def test_power_main_uses_it_for_every_racy_elapsed_time(self):
        c = code(MAIN / "power_main.cpp")
        self.assertIn("in.idle_ms = ew_power_elapsed_ms(now, last_act);", c)
        self.assertIn("ew_power_elapsed_ms(now, S.last_wake_ms)", c)
        self.assertIn("ew_power_elapsed_ms(now, lock_since_ms)", func_body(c, "uint32_t standby_ms("))
        self.assertNotRegex(c, r"=\s*now\s*-\s*(last_act|S\.last_wake_ms|lock_since)")      # 不准再有裸的 now - X 當經過時間
        self.assertNotRegex(c, r"\?\s*now\s*-\s*S\.last_wake_ms")

    def test_board_activity_stamps_are_not_subtracted_unsigned(self):
        # 板子層的時間用 int64 微秒（相減有號，競爭只會得到負數、不會繞成巨大正數）；32 位元的活動時間戳只做有號比較（t - k > 0）
        k = code(BOARD / "board_keys.cpp")
        self.assertIn("static_cast<int32_t>(t - k) > 0", func_body(k, "uint32_t input_last_activity_ms("))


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
        self.assertEqual(policy(in_standby=1, idle_ms=4 * MIN), (LIGHT_SLEEP, P15))

    def test_usb_never_light_sleeps(self):
        for idle in (0, 3 * MIN, 600 * MIN):
            self.assertEqual(policy(in_standby=1, on_usb=1, idle_ms=idle)[0], STAY)
        self.assertEqual(policy(on_usb=1, idle_ms=3 * MIN)[0], ENTER_STANDBY)       # USB 接著照樣換待機畫面，只是不睡

    def test_ota_blocks_sleep_and_standby(self):
        self.assertEqual(policy(ota_active=1, idle_ms=99 * MIN)[0], STAY)
        self.assertEqual(policy(ota_active=1, in_standby=1, idle_ms=99 * MIN)[0], STAY)

    def test_keep_awake_blocks_sleep_and_standby(self):
        self.assertEqual(policy(keep_awake=1, idle_ms=99 * MIN)[0], STAY)
        self.assertEqual(policy(keep_awake=1, in_standby=1)[0], STAY)

    def test_the_policy_has_no_power_key_input(self):
        """電源鍵短按是系統層的輸入（ew_system_power_click，tests/test_sys_home.py），不是政策的輸入：政策只因閒置進待機，剛有輸入（idle 0）不進。"""
        names = {name for name, _ in PowerInput._fields_}
        self.assertFalse({"power_click", "click"} & names)
        self.assertEqual(policy(idle_ms=0)[0], STAY)
        self.assertEqual(policy(idle_ms=3 * MIN)[0], ENTER_STANDBY)                 # 閒置鎖定照舊
        self.assertEqual(policy(idle_ms=3 * MIN, keep_awake=1)[0], STAY)            # 規則 1 只擋政策自己的閒置鎖定，不擋使用者按電源鍵

    def test_standby_timer_is_the_sync_period_when_the_clock_is_not_trusted(self):
        self.assertEqual(policy(in_standby=1)[1], P15)

    def test_sync_window_sleeps_when_the_hub_says_nothing_more_is_queued_after_one_redraw_of_the_lock_screen(self):
        """T1: no fixed grace time. The Hub said settled (or the cap passed): END_SYNC once (the lock screen is redrawn from what the window brought), then sleep."""
        w = dict(in_standby=1, sync_window=1, idle_ms=99 * MIN)
        self.assertEqual(policy(since_wake_ms=0, **w)[0], STAY)
        self.assertEqual(policy(since_wake_ms=1000, hub_settled=1, **w)[0], END_SYNC)                   # settled: no waiting for anything else
        self.assertEqual(policy(since_wake_ms=1000, hub_settled=1, lock_redrawn=1, screen_busy=1, **w)[0], STAY)     # the redraw is being drawn
        self.assertEqual(policy(since_wake_ms=1000, hub_settled=1, lock_redrawn=1, **w), (LIGHT_SLEEP, P15))
        self.assertEqual(policy(since_wake_ms=19000, hub_settled=0, **w)[0], STAY)                      # no marker: wait
        self.assertEqual(policy(since_wake_ms=60000, hub_settled=1, lock_redrawn=1, **w)[0], LIGHT_SLEEP)

    def test_old_hub_without_the_marker_falls_back_to_the_cap(self):
        w = dict(in_standby=1, sync_window=1, idle_ms=99 * MIN)
        self.assertEqual(policy(since_wake_ms=19999, **w)[0], STAY)
        self.assertEqual(policy(since_wake_ms=20000, **w)[0], END_SYNC)
        self.assertEqual(policy(since_wake_ms=20000, lock_redrawn=1, **w)[0], LIGHT_SLEEP)
        self.assertLess(20000, 45000)                                                                           # shorter than the old 45 s

    def test_ota_download_is_never_cut_by_the_marker_or_the_cap(self):
        for since in (0, 4000, 20000, 600000):
            self.assertEqual(policy(in_standby=1, sync_window=1, since_wake_ms=since, hub_settled=1, ota_active=1, idle_ms=99 * MIN)[0], STAY, since)

    def test_a_minute_wake_without_a_sync_window_sleeps_again_as_soon_as_the_system_layer_has_drawn_it(self):
        """T0: no radio, so nothing to wait for. busy = the tick is not drawn yet."""
        w = dict(in_standby=1, since_wake_ms=50, idle_ms=99 * MIN, ms_to_minute=59000)
        self.assertEqual(policy(screen_busy=1, **w)[0], STAY)
        self.assertEqual(policy(hub_settled=0, **w), (LIGHT_SLEEP, 59000))        # not waiting for the Hub
        self.assertEqual(policy(**dict(w, since_wake_ms=0))[0], LIGHT_SLEEP)

    def test_the_sleep_timer_ends_at_the_next_minute_when_the_clock_is_trusted_else_at_the_sync_period(self):
        self.assertEqual(policy(in_standby=1, ms_to_minute=41030), (LIGHT_SLEEP, 41030))
        self.assertEqual(policy(in_standby=1, ms_to_minute=NEVER), (LIGHT_SLEEP, P15))     # no clock: no tick, the sync period

    def test_the_system_layer_busy_blocks_every_sleep_not_the_standby_entry(self):
        self.assertEqual(policy(in_standby=1, screen_busy=1)[0], STAY)
        self.assertEqual(policy(in_standby=1, screen_busy=1, standby_ms=99 * MIN)[0], STAY)
        self.assertEqual(policy(in_standby=0, idle_ms=3 * MIN, screen_busy=1)[0], ENTER_STANDBY)

    def test_minute_boundary_is_a_pure_function(self):
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_power_ms_to_minute.restype = ctypes.c_uint32
        L.ew_power_ms_to_minute.argtypes = [ctypes.c_void_p, ctypes.c_int64]
        P = ctypes.addressof(power_profile())
        base = 1795500300 * 1000                                  # 14:05:00.000 local, a boundary
        self.assertEqual(L.ew_power_ms_to_minute(P, base), 30)       # exactly on it: the tick is due now (the margin only)
        self.assertEqual(L.ew_power_ms_to_minute(P, base + 1), 60000 - 1 + 30)
        self.assertEqual(L.ew_power_ms_to_minute(P, base + 59999), 1 + 30)
        self.assertEqual(L.ew_power_ms_to_minute(P, base + 600), 59400 + 30)
        self.assertEqual(L.ew_power_ms_to_minute(P, -1), 1 + 30)     # before the epoch: still a boundary in the future, never a wrap

    def test_the_sync_period_and_when_a_sync_is_due_come_from_the_mode_and_only_from_there(self):
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_power_sync_period_ms.restype = ctypes.c_uint32
        L.ew_power_sync_period_ms.argtypes = [ctypes.c_void_p, ctypes.c_int]
        L.ew_power_sync_due.restype = ctypes.c_int
        L.ew_power_sync_due.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
        P = ctypes.addressof(power_profile())
        self.assertEqual([L.ew_power_sync_period_ms(P, m) for m in (SYNC_LIVE, SYNC_15, SYNC_HOURLY)], [0, P15, PHOUR])
        for unknown in (3, 7, -1, 1000):
            self.assertEqual(L.ew_power_sync_period_ms(P, unknown), P15, unknown)            # an unknown value is the default, not "never" and not "always"
        slack = 30000
        for mode, period in ((SYNC_15, P15), (SYNC_HOURLY, PHOUR)):
            self.assertEqual([L.ew_power_sync_due(P, mode, t) for t in (0, period - slack - 1, period - slack, period, 99 * period)], [0, 0, 1, 1, 1], mode)
        self.assertEqual([L.ew_power_sync_due(P, SYNC_LIVE, t) for t in (0, P15, PHOUR, 0xFFFFFFFF)], [0, 0, 0, 0])   # LIVE keeps the link: there are no windows to be due
        self.assertEqual(L.ew_power_sync_due(P, SYNC_15, 0xFFFFFFFF), 1)                     # no wrap at the top of the range

    def sixty_minute_loop(self, mode, minutes=60):
        """The power loop as a model, with the real policy functions: wake at each minute boundary; the window is the sync one only when ew_power_sync_due says so."""
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_power_ms_to_minute.restype = ctypes.c_uint32
        L.ew_power_ms_to_minute.argtypes = [ctypes.c_void_p, ctypes.c_int64]
        L.ew_power_sync_due.restype = ctypes.c_int
        L.ew_power_sync_due.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
        P = ctypes.addressof(power_profile())
        epoch_ms = 1795500300 * 1000 + 20000                       # the lock begins 14:05:20
        since_sync, ticks, syncs = 0, 0, 0
        for _ in range(minutes):
            d = policy(in_standby=1, sync_mode=mode, ms_to_minute=L.ew_power_ms_to_minute(P, epoch_ms), standby_ms=0)
            self.assertEqual(d[0], LIGHT_SLEEP)
            epoch_ms += d[1]
            since_sync += d[1]
            if L.ew_power_sync_due(P, mode, since_sync):
                syncs += 1
                since_sync = 0
            ticks += 1
            self.assertEqual(epoch_ms % 60000, 30)                  # every wake is on a boundary (plus the margin)
            epoch_ms += 700                                          # the tick takes a moment, then the next sleep ends at the next boundary
            since_sync += 700
        return ticks, syncs

    def test_an_hour_in_standby_is_sixty_minute_wakes_and_four_sync_windows_by_default_and_the_other_fifty_six_never_start_the_radio(self):
        ticks, syncs = self.sixty_minute_loop(SYNC_15)
        self.assertEqual((ticks, syncs), (60, 4))
        self.assertEqual(ticks - syncs, 56)

    def test_the_hourly_mode_syncs_once_an_hour_and_the_period_is_not_a_fixed_every_tenth_tick(self):
        self.assertEqual(self.sixty_minute_loop(SYNC_HOURLY, 61), (61, 1))
        self.assertEqual(self.sixty_minute_loop(SYNC_HOURLY, 59), (59, 0))                # the sync is the 60th minute wake, not the 10th
        self.assertEqual(self.sixty_minute_loop(SYNC_15, 14), (14, 0))                    # 15 minutes: not before the 15th wake (the old fixed 10 would have synced at 10)

    def test_live_never_opens_a_window_and_never_light_sleeps_it_keeps_the_link(self):
        """LIVE: MODEM_SLEEP (the Wi-Fi link stays, the CPU sleeps by itself), whatever the clock says: no explicit light sleep, no timer."""
        for ms in (NEVER, 41030):
            self.assertEqual(policy(in_standby=1, sync_mode=SYNC_LIVE, ms_to_minute=ms), (MODEM_SLEEP, 0))
        self.assertEqual(policy(in_standby=1, sync_mode=SYNC_LIVE, screen_busy=1)[0], STAY)            # a tick or a redraw is still being drawn
        self.assertEqual(policy(in_standby=1, sync_mode=SYNC_LIVE, lock_ready=0)[0], STAY)
        self.assertEqual(policy(in_standby=1, sync_mode=SYNC_LIVE, on_usb=1)[0], STAY)                 # on USB nothing sleeps, as in every mode
        self.assertEqual(policy(in_standby=1, sync_mode=SYNC_LIVE, ota_active=1)[0], STAY)
        self.assertEqual(policy(in_standby=0, sync_mode=SYNC_LIVE, idle_ms=3 * MIN)[0], ENTER_STANDBY)  # in use: the same idle lock
        self.assertEqual(policy(in_standby=0, sync_mode=SYNC_LIVE, idle_ms=0)[0], STAY)
        # the user touched it (a boot from deep sleep is still kept awake the same way): the user rule comes first
        self.assertEqual(policy(in_standby=1, sync_mode=SYNC_LIVE, wake=WAKE_BOOT, since_wake_ms=5000, idle_ms=5000)[0], STAY)
        self.assertEqual(policy(in_standby=1, sync_mode=SYNC_LIVE, wake=WAKE_BOOT, since_wake_ms=15000, idle_ms=15000)[0], MODEM_SLEEP)

    def test_an_unknown_sync_mode_is_the_default_not_live(self):
        self.assertEqual(policy(in_standby=1, sync_mode=9), (LIGHT_SLEEP, P15))
        self.assertEqual(policy(in_standby=1, sync_mode=-1), (LIGHT_SLEEP, P15))

    def test_touch_wake_ignores_the_marker_and_goes_back_to_sleep_four_seconds_after_the_last_input(self):
        """觸控叫醒、沒解鎖（沒拖成滑桿）：不等 Hub 的標記；最後一次輸入之後閒置 4 秒就回去睡（舊版 15 秒）。一次拖動解鎖不需要更久。"""
        self.assertEqual(policy(in_standby=1, wake=WAKE_USER, since_wake_ms=1500, idle_ms=1500, hub_settled=1)[0], STAY)
        self.assertEqual(policy(in_standby=1, wake=WAKE_USER, since_wake_ms=3999, idle_ms=3999, hub_settled=1)[0], STAY)
        self.assertEqual(policy(in_standby=1, wake=WAKE_USER, since_wake_ms=4000, idle_ms=4000), (LIGHT_SLEEP, P15))
        self.assertLess(4000, 5000)                                                     # 3 到 5 秒（要求）
        self.assertLess(4000, 15000)
        # 醒來之後又碰了一下：從最後一次輸入重算
        self.assertEqual(policy(in_standby=1, wake=WAKE_USER, since_wake_ms=30000, idle_ms=2000)[0], STAY)
        self.assertEqual(policy(in_standby=1, wake=WAKE_USER, since_wake_ms=30000, idle_ms=4000)[0], LIGHT_SLEEP)
        # 輸入的時間戳沒更新（idle 很大）也不能一醒來就睡：醒來本身要滿
        self.assertEqual(policy(in_standby=1, wake=WAKE_USER, since_wake_ms=1000, idle_ms=99 * MIN)[0], STAY)

    def test_boot_from_deep_sleep_stays_awake_long_enough_for_the_user_to_see_the_slider(self):
        self.assertEqual(policy(in_standby=1, wake=WAKE_BOOT, since_wake_ms=5000, idle_ms=5000)[0], STAY)             # 開機、畫待機頁要幾秒
        self.assertEqual(policy(in_standby=1, wake=WAKE_BOOT, since_wake_ms=14999, idle_ms=14999)[0], STAY)
        self.assertEqual(policy(in_standby=1, wake=WAKE_BOOT, since_wake_ms=15000, idle_ms=15000), (LIGHT_SLEEP, P15))
        self.assertEqual(policy(in_standby=1, wake=WAKE_BOOT, since_wake_ms=20000, idle_ms=3000)[0], STAY)            # 15 秒之後有人碰：照 4 秒的規則
        self.assertEqual(policy(in_standby=1, wake=WAKE_BOOT, since_wake_ms=20000, idle_ms=4000)[0], LIGHT_SLEEP)

    def test_the_lock_screen_must_be_up_before_the_chip_sleeps(self):
        """請求了鎖定、待機頁還沒畫好：睡著會把畫面卡在一半（電子紙刷新到一半、或根本還沒畫）。"""
        self.assertEqual(policy(in_standby=1, lock_ready=0)[0], STAY)
        self.assertEqual(policy(in_standby=1, lock_ready=0, standby_ms=99 * MIN)[0], STAY)          # 到了深睡的時間也要等畫面
        self.assertEqual(policy(in_standby=1, lock_ready=1)[0], LIGHT_SLEEP)
        self.assertEqual(policy(in_standby=0, lock_ready=0, idle_ms=3 * MIN)[0], ENTER_STANDBY)   # 還沒鎖：照常進待機

    def test_a_touch_during_a_timer_wake_turns_it_into_a_user_wake(self):
        self.assertEqual(policy(in_standby=1, since_wake_ms=10000, idle_ms=3000, hub_settled=1)[0], STAY)
        self.assertEqual(policy(in_standby=1, since_wake_ms=10000, idle_ms=10000, hub_settled=1)[0], LIGHT_SLEEP)  # 輸入發生在醒來之前＝計時器醒來

    def test_the_sync_window_is_short_enough_to_matter(self):
        """目標（docs/design/metalio-power.md）：同步窗口 2–5 秒加排隊的工作；上限 20 秒。舊的 45 秒＝約 7% 的醒著比例。"""
        awake_s = 4.0                                            # 標記到了就睡的最短醒著時間
        self.assertLess(awake_s / (600 + awake_s), 0.01)
        self.assertLess(20.0 / (600 + 20.0), 0.033)              # 最壞情況（舊 Hub）也不到舊的一半

    def test_tiers(self):
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_power_tier.restype = ctypes.c_int
        L.ew_power_tier.argtypes = [ctypes.c_int] * 4
        self.assertEqual(L.ew_power_tier(0, 0, 0, 0), 2)         # the user is using it: T2
        self.assertEqual(L.ew_power_tier(1, 0, 0, 1), 1)         # the sync window of a timer wake: T1
        self.assertEqual(L.ew_power_tier(1, 0, 0, 0), 0)         # a minute tick with no window: T0
        self.assertEqual(L.ew_power_tier(1, 1, 0, 0), 2)         # woken by the user in standby: T2
        self.assertEqual(L.ew_power_tier(1, 0, 1, 0), 3)         # OTA: T3
        self.assertEqual(L.ew_power_tier(0, 0, 1, 0), 3)

    def test_cpu_frequency_per_tier_is_the_factorys(self):
        """原廠 power_policy.cc ApplyLocked：除了 AppIdle（設定 80／160／240，預設 240）一律 CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ＝240。"""
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_power_cpu_mhz.restype = ctypes.c_int
        L.ew_power_cpu_mhz.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        P = ctypes.addressof(power_profile())
        for tier in (1, 2, 3):
            for idle in (80, 160, 240, 0, 999):
                self.assertEqual(L.ew_power_cpu_mhz(P, tier, idle), 240, (tier, idle))
        for idle in (80, 160, 240):
            self.assertEqual(L.ew_power_cpu_mhz(P, 0, idle), idle)
        self.assertEqual(L.ew_power_cpu_mhz(P, 0, 123), 240)        # 原廠 NormalizeIdleMhz：不認得的值歸一成預設 240

    def test_the_policy_source_is_portable_and_pure(self):
        for name in ("power_policy.c", "power_policy.h"):
            c = code(ROOT / "firmware" / "ew_system" / name)
            for bad in (r"esp_", r"freertos", r"FreeRTOS", r"molt", r"driver/", r"\bgpio_", r"#include\s+<(?!stdint)"):
                self.assertIsNone(re.search(bad, c), (name, bad))
            self.assertIsNone(re.search(r"(?m)^static\s+(?!const)[^(]*;", c), name)   # 沒有可變的檔案層級狀態：輸入全由呼叫端給


HOUR = 60 * MIN


class DeepSleepPolicy(unittest.TestCase):
    """Deep sleep only when it pays off (PWR-3): the battery is below 15 percent (not charging), or the lock has lasted 8 hours. Otherwise the device stays in the minute-clock loop. The clock cannot tick in
    deep sleep, so the lock screen shows --:-- first (PAUSE_CLOCK, a partial refresh) and only then the sleep. 原廠沒有深睡（待機 30 分鐘直接關機，[CZ] power_policy_priv.h:28-33）。"""

    def test_the_old_thirty_minute_rule_is_gone_the_device_stays_in_the_minute_clock_loop(self):
        for standby in (0, 30 * MIN, 31 * MIN, 2 * HOUR, 7 * HOUR + 59 * MIN):
            self.assertEqual(policy(in_standby=1, standby_ms=standby)[0], LIGHT_SLEEP, standby)
        for mode in (SYNC_LIVE, SYNC_15, SYNC_HOURLY):
            self.assertIn(policy(in_standby=1, standby_ms=2 * HOUR, sync_mode=mode)[0], (LIGHT_SLEEP, MODEM_SLEEP))

    def test_after_eight_hours_locked_the_clock_is_paused_then_deep_sleep(self):
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR - 1)[0], LIGHT_SLEEP)
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR)[0], PAUSE_CLOCK)                     # first the screen says the clock is stopped
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR, clock_paused=1)[0], DEEP_SLEEP)
        self.assertEqual(policy(in_standby=1, standby_ms=30 * HOUR, clock_paused=1)[0], DEEP_SLEEP)
        for mode in (SYNC_LIVE, SYNC_15, SYNC_HOURLY):                                                   # the same in every sync mode
            self.assertEqual(policy(in_standby=1, standby_ms=9 * HOUR, sync_mode=mode)[0], PAUSE_CLOCK, mode)
            self.assertEqual(policy(in_standby=1, standby_ms=9 * HOUR, sync_mode=mode, clock_paused=1)[0], DEEP_SLEEP, mode)

    def test_below_fifteen_percent_on_battery_the_clock_is_paused_then_deep_sleep(self):
        self.assertEqual(policy(in_standby=1, battery_pct=15)[0], LIGHT_SLEEP)                          # not below 15
        self.assertEqual(policy(in_standby=1, battery_pct=14)[0], PAUSE_CLOCK)
        self.assertEqual(policy(in_standby=1, battery_pct=14, clock_paused=1)[0], DEEP_SLEEP)
        self.assertEqual(policy(in_standby=1, battery_pct=0, clock_paused=1)[0], DEEP_SLEEP)
        self.assertEqual(policy(in_standby=1, battery_pct=100)[0], LIGHT_SLEEP)
        self.assertEqual(policy(in_standby=1, battery_pct=-1)[0], LIGHT_SLEEP)                          # an unreadable gauge is not a reason to stop the clock

    def test_the_clock_is_paused_and_drawn_before_the_sleep(self):
        self.assertEqual(policy(in_standby=1, battery_pct=10, clock_paused=1, screen_busy=1)[0], STAY)  # --:-- is being drawn: the panel is not cut
        self.assertEqual(policy(in_standby=1, battery_pct=10, clock_paused=0, screen_busy=1)[0], STAY)
        self.assertEqual(policy(in_standby=1, battery_pct=10, lock_ready=0)[0], STAY)                   # the lock screen is not there yet
        self.assertEqual(policy(in_standby=1, battery_pct=10, clock_paused=1, lock_ready=0)[0], STAY)

    def test_usb_never_deep_sleeps_and_a_paused_clock_comes_back_when_the_reason_is_gone(self):
        for standby, pct in ((0, 5), (8 * HOUR, 60), (30 * HOUR, 1)):
            self.assertEqual(policy(in_standby=1, on_usb=1, standby_ms=standby, battery_pct=pct)[0], STAY, (standby, pct))
        self.assertEqual(policy(in_standby=1, on_usb=1, battery_pct=5, clock_paused=1)[0], RESUME_CLOCK)   # the charger came: the clock ticks again
        self.assertEqual(policy(in_standby=1, battery_pct=60, clock_paused=1, standby_ms=HOUR)[0], RESUME_CLOCK)   # the battery came back above 15
        self.assertEqual(policy(in_standby=1, battery_pct=5, clock_paused=1)[0], DEEP_SLEEP)               # still due: stays paused
        self.assertEqual(policy(in_standby=1, battery_pct=60, clock_paused=0)[0], LIGHT_SLEEP)              # nothing to resume

    def test_ota_and_keep_awake_block_deep_sleep(self):
        self.assertEqual(policy(in_standby=1, standby_ms=99 * HOUR, ota_active=1)[0], STAY)
        self.assertEqual(policy(in_standby=1, standby_ms=99 * HOUR, keep_awake=1)[0], STAY)
        self.assertEqual(policy(in_standby=1, battery_pct=3, ota_active=1)[0], STAY)

    def test_not_in_standby_never_deep_sleeps(self):
        self.assertEqual(policy(in_standby=0, idle_ms=99 * MIN, standby_ms=99 * HOUR, battery_pct=2)[0], ENTER_STANDBY)
        self.assertEqual(policy(in_standby=0, idle_ms=0, standby_ms=99 * HOUR, battery_pct=2)[0], STAY)

    def test_a_person_who_just_touched_it_is_never_put_to_deep_sleep_under_the_finger(self):
        low = dict(in_standby=1, battery_pct=8)
        self.assertEqual(policy(wake=WAKE_USER, since_wake_ms=1500, idle_ms=1500, **low)[0], STAY)
        self.assertEqual(policy(wake=WAKE_USER, since_wake_ms=3999, idle_ms=3999, **low)[0], STAY)
        self.assertEqual(policy(wake=WAKE_USER, since_wake_ms=4000, idle_ms=4000, **low)[0], PAUSE_CLOCK)   # untouched for 4 s: back to sleep, the deep one
        self.assertEqual(policy(wake=WAKE_BOOT, since_wake_ms=14999, idle_ms=14999, **low)[0], STAY)        # a boot from deep sleep at low battery: the slider can be used
        self.assertEqual(policy(wake=WAKE_BOOT, since_wake_ms=15000, idle_ms=15000, **low)[0], PAUSE_CLOCK)
        self.assertEqual(policy(wake=WAKE_TIMER, since_wake_ms=30000, idle_ms=2000, **low)[0], STAY)        # an input after the timer wake is a user wake
        self.assertEqual(policy(wake=WAKE_USER, since_wake_ms=1500, idle_ms=1500, in_standby=1, standby_ms=9 * HOUR)[0], STAY)

    def test_a_sync_window_is_not_waited_for_when_a_deep_sleep_is_due(self):
        w = dict(in_standby=1, sync_window=1, since_wake_ms=1000, idle_ms=99 * MIN)
        self.assertEqual(policy(battery_pct=8, **w)[0], PAUSE_CLOCK)                                       # a sync is no use at 8 percent
        self.assertEqual(policy(battery_pct=60, **w)[0], STAY)                                             # the rule of the window still holds otherwise
        self.assertEqual(policy(battery_pct=8, clock_paused=1, **w)[0], DEEP_SLEEP)

    def test_the_last_light_sleep_ends_at_the_long_idle_deep_sleep_time(self):
        self.assertEqual(policy(in_standby=1, standby_ms=0), (LIGHT_SLEEP, P15))
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR - 5 * MIN), (LIGHT_SLEEP, 5 * MIN))     # 5 minutes left to 8 hours: sleep 5 minutes, then the clock is paused
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR - 1500), (LIGHT_SLEEP, 1500))            # to the millisecond
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR - 1), (LIGHT_SLEEP, 1))
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR - 20000, ms_to_minute=40000), (LIGHT_SLEEP, 20000))   # the minute is later than the deep sleep: cut to it
        self.assertEqual(policy(in_standby=1, standby_ms=8 * HOUR - 20000, ms_to_minute=5000), (LIGHT_SLEEP, 5000))     # the minute is sooner: the minute wins

    def test_the_boundary_is_reached_even_if_every_wake_is_a_timer_wake(self):
        """From the lock on: minute wakes with a short awake time each; the loop ends with PAUSE_CLOCK, then DEEP_SLEEP, at 8 hours and not much later."""
        standby_ms = 0
        for _ in range(2000):
            act, timer = policy(in_standby=1, standby_ms=standby_ms, since_wake_ms=NEVER if standby_ms == 0 else 800, idle_ms=99 * HOUR, ms_to_minute=59000)
            if act != LIGHT_SLEEP:
                break
            standby_ms += timer + 800
        self.assertEqual(act, PAUSE_CLOCK)
        self.assertGreaterEqual(standby_ms, 8 * HOUR)
        self.assertLess(standby_ms, 8 * HOUR + 2 * MIN)
        self.assertEqual(policy(in_standby=1, standby_ms=standby_ms, since_wake_ms=800, idle_ms=99 * HOUR, clock_paused=1)[0], DEEP_SLEEP)

    def test_deep_due_and_ota_allowed_are_pure_functions(self):
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_power_deep_due.restype = ctypes.c_int
        L.ew_power_deep_due.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
        L.ew_power_ota_allowed.restype = ctypes.c_int
        L.ew_power_ota_allowed.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        PP = ctypes.addressof(power_profile())
        deep = lambda *a: L.ew_power_deep_due(PP, *a)
        self.assertEqual([deep(p, 0, 0) for p in (-1, 0, 14, 15, 16, 100)], [0, 1, 1, 0, 0, 0])
        self.assertEqual([deep(60, 0, t) for t in (0, 8 * HOUR - 1, 8 * HOUR, 0xFFFFFFFF)], [0, 0, 1, 1])
        self.assertEqual([deep(p, 1, 99 * HOUR) for p in (-1, 0, 14, 100)], [0, 0, 0, 0])              # USB: never
        ok = lambda *a: L.ew_power_ota_allowed(PP, *a)
        self.assertEqual([ok(p, 0) for p in (-1, 0, 29, 30, 31, 100)], [0, 0, 0, 0, 1, 1])            # more than 30, not 30 and above
        self.assertEqual([ok(p, 1) for p in (-1, 0, 5, 30, 100)], [1, 1, 1, 1, 1])                    # on USB at any level
        p = power_profile()                                                                # 門檻是 Metalio shell 的資料
        self.assertEqual((p.deep_batt_pct, p.deep_idle_ms, p.ota_min_batt_pct), (15, 28800000, 30))
        self.assertEqual((list(p.sync_period_ms), p.sync_slack_ms), ([0, 15 * 60000, 60 * 60000], 30000))

    def test_nothing_is_left_of_the_thirty_minute_deep_sleep(self):
        h = code(ROOT / "firmware" / "ew_system" / "power_policy.h") + code(ROOT / "firmware" / "ew_system" / "power_policy.c")
        for gone in ("EW_POWER_DEEP_MIN_DEFAULT", "EW_POWER_DEEP_MIN_MAX", "EW_POWER_DEEP_NEVER", "deep_sleep_min", "EW_POWER_SYNC_PERIOD_MS"):
            self.assertNotIn(gone, h, gone)
        self.assertNotIn("deep_sleep_min", {name for name, _ in PowerInput._fields_})
        k = (MAIN / "Kconfig.projbuild").read_text()
        self.assertNotIn("METALIO_DEEP_SLEEP", k)
        self.assertNotIn("kDeepSleepMin", read(MAIN / "power_main.cpp"))


class LowBatteryRule(unittest.TestCase):
    """[CZ] battery_uv_shutdown.cc:21-24,86-104：VBAT 在 2500–3200 mV（含 2500、不含 3200）且沒有在充電（電流 ≤ 5 mA；讀不到電流當沒在充）→ 低電量關機。"""

    def L(self):
        L = ctypes.CDLL(str(build("build/libew_power.so")))
        L.ew_power_low_battery.restype = ctypes.c_int
        L.ew_power_low_battery.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_int]
        return L

    def test_low_battery_rule_matches_factory_thresholds(self):
        g = self.L().ew_power_low_battery
        f = lambda mv, known, ma: g(ctypes.addressof(power_profile()), mv, known, ma)
        self.assertEqual(f(3199, 1, 0), 1)
        self.assertEqual(f(3200, 1, 0), 0)                # 門檻 kShutdownThresholdMv＝3200：不含
        self.assertEqual(f(2500, 1, 0), 1)                # kValidVbatMinMv＝2500：含
        self.assertEqual(f(2499, 1, 0), 0)                # 低於它當成讀壞了
        self.assertEqual(f(0, 1, 0), 0)                   # 讀不到電壓（board::battery_millivolts 回 0）
        self.assertEqual(f(4000, 1, -300), 0)

    def test_charging_current_above_5_ma_blocks_it(self):
        g = self.L().ew_power_low_battery
        f = lambda mv, known, ma: g(ctypes.addressof(power_profile()), mv, known, ma)
        self.assertEqual(f(3100, 1, 5), 1)                # kChargingCurrentMa＝5：要「大於」才算在充
        self.assertEqual(f(3100, 1, 6), 0)
        self.assertEqual(f(3100, 1, -200), 1)             # 放電中
        self.assertEqual(f(3100, 0, 0), 1)                # 讀不到電流：原廠 IsCharging 回 false

    def test_the_constants_are_the_factory_numbers(self):
        """門檻是 Metalio shell 的資料（metalio_shell.c），政策本身（power_policy.[ch]）一個數字都不帶。"""
        p = power_profile()
        self.assertEqual((p.batt_shutdown_mv, p.batt_valid_min_mv, p.batt_charging_ma, p.batt_notice_ms, p.batt_check_ms), (3200, 2500, 5, 2000, 1000))


class DeepSleepFirmware(unittest.TestCase):
    """T10：深睡的喚醒來源與進出順序（偏差 41、44）。原廠沒有深睡，這裡是 EdgeWeave 自己的。"""

    def body(self):
        return func_body(read(BOARD / "board_power.cpp"), "int deep_sleep(")

    def test_deep_sleep_wake_sources_ext1_gpio3_gpio1(self):
        b = self.body()
        self.assertIn("wake_mask &= ML_WAKE_POWER | ML_WAKE_TOUCH;", b)                   # 只認電源鍵與觸控
        self.assertIn("esp_sleep_enable_ext1_wakeup_io(ext1, ESP_EXT1_WAKEUP_ANY_LOW)", b)   # 任一為低
        self.assertNotIn("HIGH", b)
        self.assertIn("esp_sleep_pd_config(ESP_PD_DOMAIN_RTC_PERIPH, ESP_PD_OPTION_ON)", b)  # 內部上拉才有用
        self.assertIn("rtc_gpio_pullup_en(g)", b)
        h = (BOARD / "include" / "metalio_pins.h").read_text()
        self.assertRegex(h, r"#define ML_PIN_POWER 3\b")
        self.assertRegex(h, r"#define ML_PIN_TOUCH_INT 1\b")
        fn = func_body(read(BOARD / "board_power.cpp"), "int wake_gpio_of(")
        self.assertRegex(fn, r"case ML_WAKE_POWER: return ML_PIN_POWER;")
        self.assertRegex(fn, r"case ML_WAKE_TOUCH: return ML_PIN_TOUCH_INT;")

    def test_deep_sleep_needs_the_power_key_and_leaves_out_stuck_wake_pins(self):
        b = self.body()
        self.assertIn("ml_ls_plan(wake_mask, levels_low(wake_mask), &enable, &stuck)", b)   # 已經是低電位的腳不當喚醒源（不然一睡就醒）
        self.assertIn("(enable & ML_WAKE_POWER) == 0", b)                                    # 沒有電源鍵可叫醒就不睡
        i = b.index("(enable & ML_WAKE_POWER) == 0")
        self.assertIn("return -1;", b[i:i + 400])

    def test_everything_is_quiesced_and_held_before_the_sleep_and_given_back_if_refused(self):
        b = self.body()
        start = b.index("esp_deep_sleep_start()")
        for sname in ("display_acquire(", "tca_read_fresh(", "i2c_quiesce(", "touch_before_sleep()", "esp_sleep_enable_ext1_wakeup_io(",
                      "gpio_hold_en(static_cast<gpio_num_t>(ML_PIN_EPD_RST))", "gpio_deep_sleep_hold_en()"):
            self.assertLess(b.index(sname), start, sname)
        after = b[start:]
        for sname in ("gpio_hold_dis(", "gpio_deep_sleep_hold_dis()", "touch_after_wake(false)", "i2c_resume()", "display_release()", "return -1;"):
            self.assertIn(sname, after, sname)                                            # 被拒絕時狀態全恢復，呼叫者過一陣子再試
        self.assertGreaterEqual(b.count("display_release()"), b.count("display_acquire("))
        self.assertGreaterEqual(b.count("i2c_resume()"), b.count("i2c_quiesce("))

    def test_deep_sleep_never_turns_a_rail_off_or_writes_usb_mux(self):
        b = self.body()
        for bad in ("tca_set", "MAIN_PWR", "USB_MUX_SEL", "SCREEN_SOCKET_PWR", "touch_enter_sleep", "PWR_KEY_PULSE"):
            self.assertNotIn(bad, b, bad)

    def test_deep_sleep_waits_are_bounded(self):
        b = self.body()
        self.assertNotIn("portMAX_DELAY", b)
        self.assertRegex(b, r"display_acquire\(kDisplayLockMs\)")
        self.assertRegex(b, r"i2c_quiesce\(kI2cQuiesceMs\)")

    def test_boot_releases_the_pin_holds_a_deep_sleep_left_behind(self):
        b = func_body(read(BOARD / "board_power.cpp"), "bool power_init()")
        self.assertLess(b.index("gpio_hold_dis(static_cast<gpio_num_t>(ML_PIN_EPD_RST))"), b.index("i2c_open()"))
        self.assertIn("gpio_deep_sleep_hold_dis()", b)
        self.assertIn("esp_sleep_get_ext1_wakeup_status()", b)

    def test_power_main_drops_the_link_and_wifi_before_deep_sleep(self):
        body = func_body(read(MAIN / "power_main.cpp"), "void do_deep_sleep(")
        order = [body.index(sname) for sname in ("radio_down()", "board::deep_sleep(", "radio_up()")]
        self.assertEqual(order, sorted(order))
        r = read(MAIN / "power_main.cpp")
        down = func_body(r, "void radio_down()")
        self.assertLess(down.index("g_drop_link()"), down.index("wifi_pause()"))     # 先關到 Hub 的連線，再停 Wi-Fi
        self.assertIn("ML_WAKE_POWER | ML_WAKE_TOUCH", body)
        self.assertIn("sleep_retry_at_ms", body)                                          # 沒睡成就過一陣子再試

    def test_power_main_feeds_the_policy_and_acts_on_what_it_decides(self):
        c = read(MAIN / "power_main.cpp")
        self.assertIn("in.standby_ms = locked ? standby_ms(now, lock_since) : 0;", c)
        self.assertIn("in.sync_mode = system_sync_mode();", c)
        self.assertIn("in.battery_pct = locked ? battery_percent() : -1;", c)
        self.assertIn("in.clock_paused = locked ? system_lock_clock_paused() : 0;", c)
        self.assertIn("d.action == EW_POWER_DEEP_SLEEP", c)
        self.assertIn("system_lock_pause_clock(d.action == EW_POWER_PAUSE_CLOCK ? 1 : 0)", c)
        self.assertNotIn("CONFIG_METALIO_DEEP_SLEEP", c)                                     # no second switch: the policy decides when it pays off
        i = c.index("d.action == EW_POWER_DEEP_SLEEP")
        self.assertIn("do_deep_sleep(in.standby_ms)", c[i:i + 200])

    def test_standby_time_counts_timer_sleeps_even_if_esp_timer_stood_still(self):
        c = read(MAIN / "power_main.cpp")
        body = func_body(c, "uint32_t standby_ms(")
        self.assertIn("elapsed > S.slept_in_standby_ms ? elapsed : S.slept_in_standby_ms", body)
        self.assertIn("S.slept_in_standby_ms += timer_ms;", func_body(c, "void do_light_sleep("))
        self.assertIn("S.slept_in_standby_ms = 0;", c)                                    # 每次進待機重算

    def test_the_power_off_usb_fallback_still_wakes_by_the_power_key_only(self):
        body = func_body(read(BOARD / "board_power.cpp"), "[[noreturn]] void power_off_now()")
        self.assertIn("esp_sleep_enable_ext1_wakeup_io(1ULL << ML_PIN_POWER, ESP_EXT1_WAKEUP_ANY_LOW)", body)


class LowBatteryFirmware(unittest.TestCase):
    """T10：低電量關機的流程照原廠 battery_uv_shutdown.cc（偏差 42）。"""

    def test_the_check_skips_ota_runs_every_second_and_reads_the_current_only_when_the_voltage_is_low(self):
        body = func_body(read(MAIN / "power_main.cpp"), "void check_low_battery(")
        self.assertIn("if (ota ||", body)
        self.assertIn("now + METALIO_POWER.batt_check_ms", body)
        i_v = body.index("board::battery_millivolts()")
        i_c = body.index("board::battery_current_ma(")
        self.assertLess(i_v, i_c)
        self.assertIn("ew_power_low_battery(&METALIO_POWER, mv, 0, 0)", body[i_v:i_c])
        self.assertIn("low_battery_shutdown(mv)", body)
        loop = read(MAIN / "power_main.cpp")
        self.assertIn("check_low_battery(now, ota);", loop)

    def test_notice_then_wait_then_the_normal_shutdown(self):
        body = func_body(read(MAIN / "power_main.cpp"), "[[noreturn]] void low_battery_shutdown(")
        order = [body.index(sname) for sname in ("power_off_prepare()", "display_acquire(", "draw_screen(1,", "vTaskDelay(pdMS_TO_TICKS(METALIO_POWER.batt_notice_ms))", "shutdown_now(EW_SHUTDOWN_LOW_BATTERY)")]
        self.assertEqual(order, sorted(order))                                            # 觸控先睡 → 提示（整頁）→ 停 2 秒 → 一般關機（關機畫面、脈衝）
        self.assertNotIn("portMAX_DELAY", body)

    def test_the_shutdown_screen_reads_the_live_keymap_clock_and_battery(self):
        c = read(MAIN / "power_main.cpp")
        body = func_body(c, "void draw_screen(")
        self.assertIn("system_keymap(&in.keymap)", body)
        self.assertIn("clock_main_now(nullptr, &clk)", body)
        self.assertIn('strcmp(clk.source, "none") != 0', body)                            # 沒有對時就不印時間
        self.assertIn("ew_shutdown_render(&cv, &in, nullptr)", body)
        self.assertIn("ew_lowbatt_render(&cv, battery_pct, nullptr)", body)
        self.assertNotIn("POWER OFF", c)                                                  # 簡易畫面已換成動態的
        self.assertIn("in.title = system_device_title();", body)                          # 名稱來自節點的顯示名稱，不寫死
        self.assertIn("in.todo_n = 0;", body)                                             # 待辦：骨架
        self.assertIn("MALLOC_CAP_SPIRAM", body)                                          # 大東西放 PSRAM
        self.assertIn("heap_caps_free(work)", body)

    def test_the_screen_is_presented_as_a_full_refresh_under_the_panel_lock(self):
        body = func_body(read(MAIN / "power_main.cpp"), "bool present_full(")
        self.assertIn("board::display_acquire(kShutdownLockMs)", body)
        self.assertNotIn("p.partial = true", body)
        self.assertIn("p.standby = true;", body)                                          # T11 的 STANDBY 模式，關機畫面與低電量提示共用這一個函式、不另開路徑
        self.assertIn("board::display_release()", body)

    def test_a_missing_font_or_workspace_never_stops_the_power_off(self):
        body = func_body(read(MAIN / "power_main.cpp"), "void draw_screen(")
        self.assertIn("powering off without it", body)                                    # 畫不出來只記 log，照樣關機
        sd = func_body(read(MAIN / "power_main.cpp"), "[[noreturn]] void shutdown_now(int reason)")
        self.assertIn("board::power_off_now()", sd)


class RescueImageHasNone(unittest.TestCase):
    def test_the_rescue_branch_lists_none_of_the_power_screens_or_policy(self):
        cm = (MAIN / "CMakeLists.txt").read_text(encoding="utf-8")
        rescue_branch, main_branch = cm.split("if(CONFIG_EW_RESCUE_IMAGE)")[1].split("else()", 1)
        for name in ("power_main", "shutdown_screen", "power_policy", "system_main", "clock_main"):
            self.assertNotIn(name, rescue_branch, name)
        self.assertIn("power_main.cpp", main_branch)
        r = code(MAIN / "rescue_main.c")
        for name in ("shutdown_screen", "ew_shutdown", "ew_lowbatt", "power_policy", "deep_sleep(", "ew_system"):
            self.assertNotIn(name, r, name)

    def test_the_power_task_is_a_stub_in_the_rescue_image(self):
        h = (MAIN / "power_main.h").read_text(encoding="utf-8")
        self.assertIn("#if !CONFIG_EW_RESCUE_IMAGE", h)
        self.assertIn("static inline void power_main_start(", h)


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


class DateTime(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int) for n in ("year", "mon", "day", "wday", "hour", "min", "sec")]


def pcf():
    L = logic()
    L.ml_pcf8563_decode.restype = ctypes.c_int
    L.ml_pcf8563_decode.argtypes = [ctypes.c_char_p, ctypes.POINTER(DateTime)]
    L.ml_pcf8563_encode.restype = ctypes.c_int
    L.ml_pcf8563_encode.argtypes = [ctypes.POINTER(DateTime), ctypes.c_char_p]
    return L


class Pcf8563(unittest.TestCase):
    """PCF8563 的 7 個時間暫存器（原廠 pcf8563.cc 的 GetTime／SetTime）。"""

    def decode(self, raw):
        dt = DateTime()
        rc = pcf().ml_pcf8563_decode(bytes(raw), ctypes.byref(dt))
        return rc, (dt.year, dt.mon, dt.day, dt.wday, dt.hour, dt.min, dt.sec)

    def test_decode_a_real_register_dump(self):
        # 2026-11-24（星期二）03:04:05
        self.assertEqual(self.decode([0x05, 0x04, 0x03, 0x24, 0x02, 0x11, 0x26]), (0, (2026, 11, 24, 2, 3, 4, 5)))

    def test_vl_bit_means_untrusted_but_still_decoded(self):
        rc, f = self.decode([0x85, 0x04, 0x03, 0x24, 0x02, 0x11, 0x26])
        self.assertEqual((rc, f), (1, (2026, 11, 24, 2, 3, 4, 5)))

    def test_century_bit_and_unused_bits_are_masked_like_the_factory(self):
        self.assertEqual(self.decode([0x05 | 0x00, 0x04 | 0x80, 0x03 | 0xC0, 0x24 | 0xC0, 0x02 | 0xF8, 0x11 | 0x80, 0x26])[0], 0)

    def test_impossible_contents_are_not_a_time(self):
        for raw in ([0x5A, 0, 0, 1, 0, 1, 0x26],          # BCD 不合法
                    [0x60, 0, 0, 1, 0, 1, 0x26],          # 秒 60
                    [0, 0x60, 0, 1, 0, 1, 0x26],          # 分 60
                    [0, 0, 0x24, 1, 0, 1, 0x26],          # 時 24
                    [0, 0, 0, 0x00, 0, 1, 0x26],          # 日 0
                    [0, 0, 0, 0x32, 0, 1, 0x26],          # 日 32
                    [0, 0, 0, 1, 7, 1, 0x26],             # 星期 7
                    [0, 0, 0, 1, 0, 0x00, 0x26],          # 月 0
                    [0, 0, 0, 1, 0, 0x13, 0x26],          # 月 13
                    [0xFF] * 7):                          # 晶片沒回應時匯流排讀到全 1
            self.assertEqual(self.decode(raw)[0], -1, raw)

    def test_encode_roundtrips_and_clears_the_vl_bit(self):
        L = pcf()
        buf = ctypes.create_string_buffer(7)
        dt = DateTime(2026, 11, 24, 2, 3, 4, 5)
        self.assertEqual(L.ml_pcf8563_encode(ctypes.byref(dt), buf), 0)
        self.assertEqual(buf.raw, bytes([0x05, 0x04, 0x03, 0x24, 0x02, 0x11, 0x26]))
        self.assertEqual(buf.raw[0] & 0x80, 0)                                   # 寫秒暫存器的同時清掉 VL
        for y in (2000, 2099):
            dt = DateTime(y, 12, 31, 6, 23, 59, 59)
            self.assertEqual(L.ml_pcf8563_encode(ctypes.byref(dt), buf), 0)
            back, _ = DateTime(), None
            self.assertEqual(L.ml_pcf8563_decode(buf.raw, ctypes.byref(back)), 0)
            self.assertEqual((back.year, back.mon, back.day, back.hour, back.min, back.sec), (y, 12, 31, 23, 59, 59))

    def test_encode_refuses_years_the_chip_cannot_hold_and_bad_fields(self):
        L = pcf()
        buf = ctypes.create_string_buffer(7)
        for dt in (DateTime(1999, 1, 1, 0, 0, 0, 0), DateTime(2100, 1, 1, 0, 0, 0, 0), DateTime(2026, 13, 1, 0, 0, 0, 0),
                   DateTime(2026, 1, 0, 0, 0, 0, 0), DateTime(2026, 1, 1, 0, 24, 0, 0), DateTime(2026, 1, 1, 0, 0, 60, 0)):
            self.assertEqual(L.ml_pcf8563_encode(ctypes.byref(dt), buf), -1)

    def test_driver_uses_the_bounded_gated_helpers_and_the_factory_registers(self):
        c = code(BOARD / "board_rtc.cpp")
        self.assertRegex(c, r"kRegSeconds = 0x02")
        self.assertRegex(c, r"kRegCtrl1 = 0x00")
        self.assertRegex(c, r"kTimeoutMs = 100")
        self.assertNotIn("i2c_master_transmit", c)             # 一律走閘門版
        self.assertIn("ml_pcf8563_decode(", c)
        self.assertIn("ML_I2C_ADDR_PCF8563", c)


def read(path):
    return code(path)


class PowerOffSequence(unittest.TestCase):
    """[CZ] power_policy.cc:548-560、power_hw.cc:342-385；偏差 25。"""

    def test_prepare_order_is_touch_sleep_then_pa_off_then_rails_held(self):
        body = func_body(read(BOARD / "board_power.cpp"), "void power_off_prepare()")
        i_touch, i_pa, i_main, i_sock = (body.index(s) for s in ("touch_enter_sleep()", "tca_set(ML_EXP_PA, false)", "tca_set(ML_EXP_MAIN_PWR, true)", "tca_set(ML_EXP_SCREEN_SOCKET_PWR, true)"))
        self.assertLess(i_touch, i_pa)
        self.assertLess(i_pa, i_main)
        self.assertLess(i_main, i_sock)

    def test_power_off_sequence_matches_factory(self):
        text = read(BOARD / "board_power.cpp")
        body = func_body(text, "[[noreturn]] void power_off_now()")
        self.assertLess(body.index("power_off_prepare()"), body.index("tca_set(ML_EXP_PWR_KEY_PULSE, true)"))     # PA 關在脈衝之前
        self.assertRegex(text, r"kPulseHalfMs = 100;")                                                           # 原廠 kPulseHalfMs
        pulse = body[body.index("while ("):body.index("// 10 秒了")] if "// 10 秒了" in body else body
        self.assertRegex(pulse, r"tca_set\(ML_EXP_PWR_KEY_PULSE, true\);\s*vTaskDelay\(pdMS_TO_TICKS\(kPulseHalfMs\)\);\s*tca_set\(ML_EXP_PWR_KEY_PULSE, false\);\s*vTaskDelay\(pdMS_TO_TICKS\(kPulseHalfMs\)\);")
        self.assertRegex(text, r"kPulseGiveUpMs = 10 \* 1000;")                                                 # USB 退路：10 秒
        self.assertRegex(body, r"while \(\(esp_timer_get_time\(\) - t0\) / 1000 < kPulseGiveUpMs\)")           # 迴圈有上界
        after = body[body.index("kPulseGiveUpMs"):]
        self.assertIn("tca_set(ML_EXP_PWR_KEY_PULSE, true)", after[after.index("}"):])                           # 放棄後脈衝回到空閒高
        self.assertIn("esp_sleep_enable_ext1_wakeup_io(1ULL << ML_PIN_POWER, ESP_EXT1_WAKEUP_ANY_LOW)", body)    # 只留電源鍵低電位喚醒
        self.assertIn("esp_deep_sleep_start()", body)

    def test_nothing_in_the_firmware_ever_writes_usb_mux_sel_low(self):
        # 任何電源路徑（關機、light sleep、深睡、低電量）都不准把 TCA9555 P0.0（USB_MUX_SEL）寫低
        for p in list(BOARD.rglob("*.cpp")) + list(BOARD.rglob("*.c")) + list(MAIN.glob("*.c*")):
            c = code(p)
            for m in re.finditer(r"tca_set\(([^)]*)\)", c):
                if "USB_MUX_SEL" in m.group(1):
                    self.assertRegex(m.group(1), r",\s*true$", "%s: %s" % (p.name, m.group(0)))
            self.assertNotRegex(c, r"tca_set\(\s*0x0*1\s*,\s*false", p.name)
            self.assertNotRegex(c, r"tca_set\(\s*\(?1u?\s*<<\s*0\)?\s*,\s*false", p.name)

    def test_shutdown_draws_before_pulses_and_freezes_the_panel(self):
        body = func_body(read(MAIN / "power_main.cpp"), "[[noreturn]] void shutdown_now(int reason)")
        order = [body.index(s) for s in ("power_off_prepare()", "draw_power_off(", "display_freeze()", "power_off_now()")]
        self.assertEqual(order, sorted(order))
        d = read(BOARD / "board_display.cpp")
        self.assertIn("if (g_frozen)", func_body(d, "int display_present("))

    def test_long_press_is_ignored_during_ota_and_takes_no_app_input(self):
        c = read(MAIN / "power_main.cpp")
        i = c.index("if (long_press)")
        self.assertIn("if (ota)", c[i:i + 120])


class LightSleep(unittest.TestCase):
    def body(self):
        return func_body(read(BOARD / "board_power.cpp"), "int sleep_core(")

    def test_light_sleep_wake_sources(self):
        text = read(BOARD / "board_power.cpp")
        body = self.body()
        self.assertRegex(text, r"kWakeBits\[\] = \{ML_WAKE_POWER, ML_WAKE_TOUCH, ML_WAKE_EXP, ML_WAKE_SIDE, ML_WAKE_BUSY\}")
        fn = func_body(text, "int wake_gpio_of(")
        for bit, pin in (("ML_WAKE_POWER", "ML_PIN_POWER"), ("ML_WAKE_TOUCH", "ML_PIN_TOUCH_INT"), ("ML_WAKE_EXP", "ML_PIN_EXP_INT"), ("ML_WAKE_BUSY", "ML_PIN_EPD_BUSY")):
            self.assertRegex(fn, r"case %s: return %s;" % (bit, pin))
        self.assertIn("return ML_PIN_BOOT", fn)
        self.assertIn("gpio_wakeup_enable(g, GPIO_INTR_LOW_LEVEL)", body)                 # 低電位叫醒
        self.assertNotIn("HIGH_LEVEL", body)
        self.assertIn("esp_sleep_enable_gpio_wakeup()", body)
        self.assertIn("esp_sleep_enable_timer_wakeup(", body)
        pins = {"POWER": 3, "TOUCH_INT": 1, "EXP_INT": 2, "BOOT": 0}
        h = (BOARD / "include" / "metalio_pins.h").read_text()
        for name, n in pins.items():
            self.assertRegex(h, r"#define ML_PIN_%s %d\b" % (name, n))

    def test_epd_rst_hold_is_paired_around_the_sleep(self):
        body = self.body()
        en, dis = "gpio_hold_en(static_cast<gpio_num_t>(ML_PIN_EPD_RST))", "gpio_hold_dis(static_cast<gpio_num_t>(ML_PIN_EPD_RST))"
        self.assertEqual(body.count(en), 1)
        self.assertEqual(body.count(dis), 1)
        self.assertLess(body.index(en), body.index("esp_light_sleep_start()"))
        self.assertLess(body.index("esp_light_sleep_start()"), body.index(dis))

    def test_everything_is_quiesced_before_and_released_after(self):
        body = self.body()
        start = body.index("esp_light_sleep_start()")
        for s in ("display_acquire(", "tca_read_fresh(", "i2c_quiesce(", "charger_suspend_for_sleep()", "touch_before_sleep()"):
            self.assertLess(body.index(s), start, s)
        after = body[start:]
        for s in ("charger_resume_after_sleep()", "i2c_resume()", "input_after_wake(", "touch_after_wake(false)", "display_release()"):
            self.assertIn(s, after, s)
        # 取了幾次、放了幾次要相等（含「電源鍵按著所以不睡」的提早離開路徑）
        self.assertEqual(body.count("display_acquire("), 1)
        self.assertGreaterEqual(body.count("display_release()"), body.count("display_acquire("))
        self.assertGreaterEqual(body.count("i2c_resume()"), body.count("i2c_quiesce("))

    def test_i2c_is_not_touched_between_quiesce_and_resume(self):
        body = self.body()
        mid = body[body.index("i2c_quiesce("):body.index("i2c_resume()", body.index("esp_light_sleep_start()"))]
        for bad in ("tca_", "gauge_", "i2c_tx", "i2c_txrx", "battery_"):
            self.assertNotIn(bad, mid.replace("i2c_quiesce(", ""), bad)

    def test_a_timer_wake_is_not_user_activity(self):
        body = self.body()
        i = body.index("if (person) {")
        self.assertIn("input_after_wake();", body[i:i + 200])            # woken by a person: the touch task follows at once and the touch is not eaten (the slider needs its points)
        self.assertNotIn("ML_WAKE_TOUCH", body[i:i + 200])
        self.assertIn("touch_after_wake(false);", body[i:i + 300])       # the timer, or the panel's BUSY line: only the edge of the touch interrupt is restored, no activity is recorded
        j = body.index("const bool person")
        self.assertIn("ML_WAKE_BUSY", body[j:i])                          # the panel finishing is not a person

    def test_the_standby_sleep_never_wakes_on_the_panel_and_the_wait_for_the_panel_sleeps_silently(self):
        text = read(BOARD / "board_power.cpp")
        ls = func_body(text, "int light_sleep(")
        self.assertIn("wake_mask & ~static_cast<uint32_t>(ML_WAKE_BUSY)", ls)                 # BUSY is not a source of the standby sleep
        self.assertIn("false);", ls)
        bs = func_body(text, "int busy_sleep(")
        self.assertIn("ML_WAKE_POWER | ML_WAKE_TOUCH | ML_WAKE_BUSY", bs)                     # a touch or the power key still wakes it; the BUSY line ends it
        self.assertIn("true);", bs)
        core = self.body()
        self.assertIn("(enable & ML_WAKE_BUSY) == 0", core)                                   # BUSY already low: no sleep
        self.assertIn("return panel_wait ? -1 : 0;", core)                                    # not slept is an error for the panel wait: the caller polls, it does not spin
        self.assertEqual(core.count("if (!panel_wait) {"), 2)                                 # no log and no serial drain while waiting for the panel

    def test_the_driver_sleeps_only_in_the_wait_that_ends_a_refresh_and_only_through_the_hook(self):
        c = code(BOARD / "ssd1677.c")
        self.assertIn("sleepy && d->busy_sleep != NULL && d->busy_sleep(timeout_ms - elapsed) == 0", c)
        self.assertEqual(c.count("wait_busy_ex(d, timeout_ms, what, true)"), 1)             # the 0x20 ACTIVATE wait in activate()
        self.assertIn("wait_busy_ex(d, timeout_ms, what, false)", c)                          # every other wait polls
        d = code(BOARD / "board_display.cpp")
        self.assertIn("int busy_sleep_hook(uint32_t max_ms) { return g_busy_sleep ? busy_sleep(max_ms) : -1; }", d)
        self.assertIn("cfg.busy_sleep = busy_sleep_hook;", d)
        flag = func_body(d, "bool display_busy_sleep(")
        self.assertLess(flag.index("display_acquire("), flag.index("g_busy_sleep = on;"))      # the flag changes with the panel lock held: never in the middle of a refresh
        self.assertLess(flag.index("g_busy_sleep = on;"), flag.index("display_release()"))

    def test_the_radio_owns_when_the_cpu_may_sleep_through_a_refresh(self):
        c = read(MAIN / "power_main.cpp")
        down = func_body(c, "void radio_down()")
        up = func_body(c, "void radio_up()")
        self.assertLess(down.index("wifi_pause();"), down.index("board::display_busy_sleep(true);"))   # allowed only after Wi-Fi is stopped
        self.assertLess(up.index("board::display_busy_sleep(false);"), up.index("wifi_resume();"))     # forbidden before Wi-Fi starts
        self.assertEqual(c.count("display_busy_sleep("), 2)                                            # nobody else decides it

    def test_clock_does_not_touch_esp_netif_before_wifi_is_initialised(self):
        c = read(MAIN / "clock_main.cpp")
        h = func_body(c, "bool have_ip()")
        self.assertLess(h.index("esp_wifi_get_mode("), h.index("esp_netif_get_handle_from_ifkey("))

    def test_the_sleep_does_not_turn_the_rails_off_or_touch_usb_mux(self):
        body = self.body()
        for bad in ("tca_set", "MAIN_PWR", "USB_MUX_SEL", "SCREEN_SOCKET_PWR", "touch_enter_sleep"):
            self.assertNotIn(bad, body, bad)          # MAIN_PWR 不關、觸控晶片不睡（它是喚醒來源）：偏差 22

    def test_waits_are_bounded(self):
        for name in ("board_touch.cpp", "board_keys.cpp", "board_rtc.cpp", "board_display.cpp"):
            self.assertNotIn("portMAX_DELAY", read(BOARD / name), name)
        for name in ("power_main.cpp", "clock_main.cpp"):
            self.assertNotIn("portMAX_DELAY", read(MAIN / name), name)
        self.assertNotIn("portMAX_DELAY", self.body())
        self.assertRegex(read(BOARD / "board_power.cpp"), r"kSleepTimerMaxMs = 3600u \* 1000u;")

    def test_power_main_stops_wifi_and_drops_the_link_around_the_sleep(self):
        c = read(MAIN / "power_main.cpp")
        body = func_body(c, "void do_light_sleep(")
        order = [body.index(s) for s in ("radio_down()", "board::light_sleep(", "radio_up()")]
        self.assertEqual(order, sorted(order))
        down = func_body(c, "void radio_down()")
        self.assertLess(down.index("g_drop_link()"), down.index("wifi_pause()"))     # 先關到 Hub 的連線，再停 Wi-Fi
        self.assertIn("if (g_wifi_off) {", down)                                      # 已經停著（碰螢幕叫醒沒解鎖）就不再停一次
        self.assertIn("esp_wifi_stop()", c)
        self.assertIn("esp_wifi_start()", c)
        self.assertNotIn("esp_wifi_deinit", c)

    def test_usb_never_sleeps_and_ota_blocks_it_in_the_loop(self):
        c = read(MAIN / "power_main.cpp")
        self.assertIn("in.on_usb = board::usb_present()", c)
        self.assertIn("in.ota_active = ota ? 1 : 0", c)
        self.assertIn("ew_compat_ota_active()", c)
        self.assertIn("#if CONFIG_METALIO_LIGHT_SLEEP", c)


class TouchInterrupt(unittest.TestCase):
    def test_touch_uses_falling_edge_isr(self):
        c = read(BOARD / "board_touch.cpp")
        self.assertIn("GPIO_INTR_NEGEDGE", c)
        self.assertRegex(c, r"gpio_isr_handler_add\(static_cast<gpio_num_t>\(ML_PIN_TOUCH_INT\), touch_isr")
        self.assertIn("vTaskNotifyGiveFromISR", func_body(c, "void IRAM_ATTR touch_isr("))
        self.assertIn("IRAM_ATTR", c)

    def test_touch_task_waits_for_the_interrupt_and_only_polls_while_a_finger_is_down(self):
        c = read(BOARD / "board_touch.cpp")
        body = func_body(c, "void touch_task(")
        self.assertRegex(c, r"kActivePeriodMs = 10;")                         # 手指在時：原廠 10 ms
        self.assertRegex(c, r"kIdleWaitMs = 1000;")                           # 閒置：等中斷，保險讀 1 秒
        self.assertIn("ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(kIdleWaitMs))", body)
        i = body.index("if (active)")
        self.assertIn("vTaskDelay(pdMS_TO_TICKS(kActivePeriodMs))", body[i:i + 120])    # 10 ms 的延遲只在「手指在」的分支
        self.assertNotRegex(body, r"vTaskDelay\(pdMS_TO_TICKS\(10\)\)")
        keys = read(BOARD / "board_keys.cpp")
        self.assertNotIn("touch_step", keys)                                  # 輸入任務不再每 10 ms 驅動觸控
        self.assertNotIn("touch_step", (BOARD / "include" / "board_touch.hpp").read_text())

    def test_the_wake_touch_is_tracked_at_once_and_never_swallowed(self):
        """偏差 52：叫醒的接觸不吃（沒有 g_swallow）；人叫醒就記活動、立刻叫觸控 task 讀，之後每 10 ms 追蹤到最後一次中斷或接觸之後 kLingerMs。"""
        c = read(BOARD / "board_touch.cpp")
        self.assertNotIn("swallow", c.lower())
        self.assertRegex(c, r"kLingerMs = 150;")
        self.assertIn("< kLingerMs", func_body(c, "void touch_task("))
        body = func_body(c, "void touch_after_wake(")
        self.assertIn("if (user_wake) {", body)
        self.assertLess(body.index("g_last_act_ms.store("), body.index("xTaskNotifyGive(g_task)"))
        self.assertIn("GPIO_INTR_NEGEDGE", body)                              # gpio_wakeup_enable 把 INT 改成低電位，醒來要改回下降沿
        self.assertIn("xTaskNotifyGive(g_task)", body)                        # 手指還壓著：INT 沒有新的邊緣，要主動讀一次
        self.assertIn("gpio_intr_disable", func_body(c, "void touch_before_sleep("))

    def test_a_single_i2c_timeout_while_flash_is_written_does_not_drop_the_touch(self):
        c = read(BOARD / "board_touch.cpp")
        body = func_body(c, "bool read_point(")
        self.assertIn("i2c_txrx(", body)                                      # 重試在 i2c_txrx 裡（偏差 21）


class PowerKey(unittest.TestCase):
    def test_power_key_ignores_press_held_at_boot(self):
        c = read(BOARD / "board_keys.cpp")
        body = func_body(c, "bool keys_init()")
        self.assertIn("const bool held = power_key_down();", body)
        self.assertIn("ml_pwrkey_init(&g_pwr, held)", body)
        self.assertLess(body.index("gpio_config(&c)"), body.index("power_key_down()"))   # 先設好 GPIO 才讀

    def test_power_key_never_reaches_node_core(self):
        keys = read(BOARD / "board_keys.cpp")
        step = func_body(keys, "void step_power(")
        self.assertNotIn("key_push(", step)                                  # 電源鍵事件不進 node_core 用的佇列
        self.assertIn("xQueueSend(g_sysq", step)
        self.assertNotIn("ML_KEYIDX_POWER", keys)
        h = (BOARD / "include" / "metalio_logic.h").read_text() if (BOARD / "include" / "metalio_logic.h").exists() else (BOARD / "metalio_logic.h").read_text()
        self.assertNotRegex(h, r"ML_KEYIDX_POWER")                            # 按鍵索引表裡沒有電源鍵：p_key 沒有東西可回傳
        a = read(MAIN / "app_main.cpp")
        self.assertNotIn("sys_key_poll", a)
        self.assertNotIn("KEY_POWER", a)
        pk = func_body(a, "int p_key(")
        self.assertIn("board::keys_poll(", pk)
        decl = (ROOT / "boards" / "metalio-e-ink4.toml").read_text()
        self.assertNotRegex(decl, r'id\s*=\s*"power"')

    def test_power_key_edges_count_as_activity_and_the_wake_hook_is_consumed_by_the_input_task(self):
        c = read(BOARD / "board_keys.cpp")
        self.assertIn("g_last_act_ms.store(t", func_body(c, "void step_power("))
        self.assertIn("g_pwr_wake.exchange(-1", func_body(c, "void step_power("))
        self.assertIn("ml_pwrkey_wake(", func_body(c, "void step_power("))


class Vbus(unittest.TestCase):
    def test_vbus_reads_reg_0x1e(self):
        c = read(BOARD / "charger.cpp")
        self.assertRegex(c, r"REG_STATUS1 = 0x1E;")
        self.assertRegex(func_body(c, "esp_err_t get_vbus_stat("), r"read_bits\(REG_STATUS1, 0x07, 0, stat\)")      # bits[2:0]（原廠 cx25601n.cc:735-741）
        self.assertIn("get_vbus_stat(&v)", func_body(c, "bool charger_vbus_stat("))

    def test_usb_present_is_one_function_with_three_pieces_of_evidence(self):
        """偏差 50：VBUS_STAT 單獨不可靠（原廠關了 DPDM）；唯一的判斷 board::usb_present 把三種證據交給純函式 ml_usb_step。"""
        p = read(BOARD / "board_power.cpp")
        u = func_body(p, "bool usb_present()")
        self.assertIn("charger_vbus_stat(&vbus)", u)                          # 充電晶片的輸入狀態
        self.assertIn("charger_chg_stat(&chg)", u)                            # 正在充電
        self.assertIn("usb_serial_jtag_is_connected()", u)                    # 主機的 SOF（接著電腦、枚舉成序列埠）
        self.assertIn("ml_usb_step(", u)                                      # 判斷在純函式裡，主機上測（tests/test_metalio_board.py UsbPresent）
        self.assertNotIn("stat != 0", u)                                      # 不能再只看 VBUS_STAT
        self.assertIn("esp_driver_usb_serial_jtag", read(BOARD / "CMakeLists.txt"))
        self.assertEqual(len(re.findall(r"\busb_present\(\)", read(MAIN / "power_main.cpp"))), 4)   # 呼叫端都經它：政策輸入、統計 log、電源紀錄、OTA 閘門

    def test_every_runtime_i2c_transfer_goes_through_the_gate(self):
        raw = re.compile(r"i2c_master_(?:transmit|transmit_receive|receive)\(")
        for p in sorted(BOARD.glob("*.cpp")):
            c = code(p)
            n = len(raw.findall(c))
            if p.name == "board_i2c.cpp":
                self.assertEqual(n, 2, p.name)                                # 閘門版本身
            elif p.name == "board_touch.cpp":
                self.assertEqual(n, 1, p.name)                                # 只有開機讀 ID（不可能在睡）
                self.assertIn("i2c_master_transmit_receive", func_body(c, "bool touch_init()"))
            else:
                self.assertEqual(n, 0, p.name)
        g = code(BOARD / "board_i2c.cpp")
        self.assertIn("kGateExtraMs = 100", g)
        self.assertNotIn("portMAX_DELAY", g)


class ClockMain(unittest.TestCase):
    def test_time_zone_string_and_offset_agree_and_servers_are_the_two_public_ones(self):
        c = read(MAIN / "clock_main.cpp")
        self.assertRegex(c, r"kTzOffsetMin = 8 \* 60;")
        self.assertRegex(c, r'kTzPosix = "CST-8";')                           # POSIX 的符號是反的：UTC+8＝CST-8
        self.assertIn('ESP_SNTP_SERVER_LIST("time.google.com", "pool.ntp.org")', c)
        self.assertIn("ESP_NETIF_SNTP_DEFAULT_CONFIG_MULTIPLE(2,", c)
        self.assertIn("CONFIG_LWIP_SNTP_MAX_SERVERS=2", (IDF / "sdkconfig.defaults").read_text())

    def test_rtc_is_applied_only_when_trusted_and_sane_and_sntp_writes_it_back(self):
        c = read(MAIN / "clock_main.cpp")
        init = func_body(c, "void clock_main_init(void)")
        self.assertIn("if (rc == 0)", init)                                    # VL＝1（rc＝1）不套用
        self.assertIn("ts >= kSaneEpoch", init)
        self.assertIn("settimeofday(", init)
        self.assertIn("board::rtc_set(", c)
        self.assertIn("g_synced.exchange(false", c)                           # 寫 RTC（I2C）在自己的 task，不在 lwIP 的回呼裡
        cb = func_body(c, "void on_sync(")
        self.assertNotIn("rtc_", cb)

    def test_no_time_is_source_none_and_zero_numbers(self):
        c = read(MAIN / "clock_main.cpp")
        body = func_body(c, "int clock_main_now(")
        self.assertIn("src == kNone || now < kSaneEpoch", body)
        self.assertNotIn("i2c", body.lower())                                  # node_core 持鎖時呼叫：只讀系統時間

    def test_app_main_only_gets_the_planned_hook_lines(self):
        a = read(MAIN / "app_main.cpp")
        self.assertIn("clock_main_init();", a)
        self.assertIn("plat.clock_now = clock_main_now;", a)
        self.assertIn("power_main_start(&g_board, g_node, drop_hub_link, nudge_reconnect);", a)
        i = a.index("void drop_hub_link()")
        self.assertIn("shutdown(fd, SHUT_RDWR)", a[i:i + 200])

    def test_power_main_follows_the_policy_header_and_kconfig(self):
        c = read(MAIN / "power_main.cpp")
        self.assertIn('#include "power_policy.h"', c)
        self.assertIn("ew_power_next(&in)", c)
        k = (MAIN / "Kconfig.projbuild").read_text()
        self.assertNotIn("METALIO_STANDBY_MIN", k)                   # 待機分鐘由系統設定（sys.settings）決定，不再是編譯時的固定值
        self.assertIn("in.standby_min = system_standby_min();", c)
        self.assertIn("config METALIO_LIGHT_SLEEP", k)
        cm = (MAIN / "CMakeLists.txt").read_text()
        self.assertIn("power_policy.c", cm)
        self.assertIn("power_main.cpp", cm)
        self.assertIn("clock_main.cpp", cm)


class SourceMdDeviations(unittest.TestCase):
    def rows(self):
        t = (BOARD / "SOURCE.md").read_text(encoding="utf-8")
        return {int(m.group(1)): m.group(0) for m in re.finditer(r"(?m)^\| (\d+) \|.*$", t[:t.index("## 還沒在真機驗過")])}

    def test_source_md_lists_new_deviations(self):
        rows = self.rows()
        want = {22: ("GPIO3", "GPIO1", "GPIO2", "GPIO0", "MAIN_PWR 不關", "觸控晶片不睡"),
                23: ("中斷", "10 ms", "輪詢", "NEGEDGE"),
                24: ("RTC", "SNTP", "VL", "CST-8"),
                25: ("10 秒", "USB", "深睡", "PWR_KEY_PULSE", "100 ms"),
                26: ("閘門",), 27: ("電源鍵", "click", "node_core"), 28: ("display_freeze",), 29: ("PM_ENABLE",),
                30: ("esp_wifi_stop",), 31: ("USB 接著不進 light sleep", "10 分鐘"), 32: ("ML_WAKE_UNKNOWN",)}
        for n, words in want.items():
            self.assertIn(n, rows, n)
            cells = [c.strip() for c in rows[n].strip().strip("|").split(" | ")]
            self.assertGreaterEqual(len(cells), 5, n)                         # # 項目 原廠怎麼做 我們改成什麼 為什麼
            self.assertTrue(all(len(c) > 8 for c in cells[2:5]), n)
            for w in words:
                self.assertIn(w, rows[n], (n, w))

    def test_t10_deviations_are_recorded_item_by_item(self):
        rows = self.rows()
        want = {41: ("深睡", "ext1", "GPIO3", "GPIO1", "MAIN_PWR 不關", "USB 接著永不深睡", "原廠沒有深睡", "kStandbyToShutdownSecDefault", "30 分鐘"),
                42: ("battery_uv_shutdown.cc", "3200", "2500", "5 mA", "2000 ms", "待機中也檢查", "沒有按鍵鎖"),
                43: ("bg_shutdown.a2i1", "QR code", "ew_keymap", "現畫", "display_freeze", "T11"),
                44: ("gpio_hold_dis", "gpio_deep_sleep_hold_dis", "EPD_RST")}
        for n, words in want.items():
            self.assertIn(n, rows, n)
            cells = [c.strip() for c in rows[n].strip().strip("|").split(" | ")]
            self.assertEqual(len(cells), 5, n)                                  # # 項目 原廠怎麼做 我們改成什麼 為什麼
            self.assertTrue(all(len(c) > 20 for c in cells[2:5]), n)
            for w in words:
                self.assertIn(w, rows[n], (n, w))

    def test_t10_unconfirmed_facts_are_listed(self):
        t = (BOARD / "SOURCE.md").read_text(encoding="utf-8")
        tail = t[t.index("## 還沒在真機驗過"):]
        for n in (27, 28, 29):
            self.assertRegex(tail, r"(?m)^%d\. " % n)
        for w in ("深睡電流", "ext1", "USB_MUX_SEL", "3.2 V", "去彈跳", "對準實體鍵"):
            self.assertIn(w, tail, w)

    def test_the_unconfirmed_hardware_facts_are_listed(self):
        t = (BOARD / "SOURCE.md").read_text(encoding="utf-8")
        tail = t[t.index("## 還沒在真機驗過"):]
        for n in range(15, 22):
            self.assertRegex(tail, r"(?m)^%d\. " % n)
        for w in ("MAIN_PWR", "INT", "VL", "ext1", "esp_timer", "VBUS_STAT"):
            self.assertIn(w, tail, w)


class CompatLayerStaysThin(unittest.TestCase):
    def test_ota_active_is_a_one_line_mapping(self):
        c = read(ROOT / "firmware" / "idf" / "common" / "ew_compat" / "ew_compat.cpp")
        self.assertIn("bool ew_compat_ota_active() { return g_push.active(); }", c)


if __name__ == "__main__":
    unittest.main()
