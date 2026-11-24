"""裝置端系統層（firmware/ew_system，Metalio 第二波 T7）：在 build/fw/edgeweave-sys-host（node_core＋ew_system＋rt_core＋ew_font，
和韌體同一份原始碼）上跑腳本情境。測試用的 app 在 tests/sysapps/（韌體要 Kconfig EW_SYS_TESTAPPS 才帶）。"""
import tempfile
import time
import unittest
from pathlib import Path

from contract import cbor
from tests.support_sys import SysHost

TILE0 = (89, 172)               # App 那一片的第一個方塊（「關於本機」，order 最小；通知併進首頁的第一片了，不在清單裡）；首頁按右鍵進 App 那一片（三片面板：通知｜首頁｜App）
SCENE = {"background": "white", "elements": [{"kind": "rect", "x": 20, "y": 20, "w": 200, "h": 80, "color": "black", "filled": True}]}


def logs_after(host, mark):
    i = host.logs.index(mark) if mark in host.logs else 0
    return host.logs[i:]


class AppLifecycle(unittest.TestCase):
    def test_boot_opens_home_and_lists_apps(self):
        with SysHost() as h:
            h.cmd("start")
            inf = h.info()
            self.assertEqual((inf["fg_kind"], inf["fg_id"]), (1, "home"))
            self.assertEqual(inf["presents"], 1)
            self.assertEqual(inf["failures"], 0)

    def test_tap_on_tile_launches_the_app(self):
        with SysHost() as h:
            h.cmd("start")
            h.key("right")
            h.touch(*TILE0)
            self.assertEqual(h.info()["fg_id"], "about")

    def test_home_key_returns_to_home(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            self.assertEqual(h.info()["fg_id"], "t_hello")
            h.key("left")
            self.assertEqual(h.info()["fg_id"], "home")

    def test_local_first_then_offline(self):
        """本機有的能力綁本機；本機沒有的必要能力 → app 不啟動、首頁最上面一行說明；選用的 → nil。"""
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_needs")
            inf = h.info()
            self.assertEqual(inf["fg_id"], "home")
            self.assertIn("『缺必要能力』停下來了", inf["notice"])
            self.assertIn("ha.entity", inf["notice"])
            self.assertFalse(h.log_has("不該跑到這裡"))
            h.cmd("launch t_optional")
            self.assertEqual(h.info()["fg_id"], "t_optional")
            self.assertTrue(h.log_has("ha is nil"))

    def test_call_after_hub_lost_returns_offline_shape(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("hub up")
            h.cmd("launch t_remote")
            self.assertTrue(h.log_has("remote ready online=true"))
            h.key("right")                                    # 右鍵＝下一頁＝app 的 NEXT
            self.assertTrue(h.log_has("read ok=true"))
            h.cmd("hub down")
            h.key("right")
            self.assertTrue(h.log_has("read ok=false error=offline"), h.logs)
            self.assertEqual(h.info()["fg_id"], "t_remote")       # 離線不當機、不停掉 app
            h.cmd("hub up")                                       # 回來發 found，同一個 handle 繼續可用
            h.key("right")
            self.assertEqual(sum(1 for line in h.logs if "read ok=true" in line), 2)

    def test_status_changed_is_sent_to_the_foreground_app_only_when_a_flag_flips(self):
        """Wi-Fi 或主機連線翻轉才發 net.status 的 changed（{link, online, hub}）；同一個狀態再通知一次、沒訂閱的前景都不會有事。"""
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_status")
            self.assertTrue(h.log_has("status ready"))
            h.cmd("hub up")
            self.assertTrue(h.log_has("status changed link=wifi online=true hub=true"), h.logs)
            h.cmd("hub up")                                       # 沒有翻轉：什麼都不發
            h.cmd("wifi up")
            self.assertEqual(sum(1 for line in h.logs if "status changed" in line), 1)
            h.cmd("wifi down")
            self.assertTrue(h.log_has("status changed link=none online=false hub=true"))
            h.cmd("hub down")
            h.cmd("wifi up")
            self.assertTrue(h.log_has("status changed link=wifi online=true hub=false"))
            self.assertEqual(sum(1 for line in h.logs if "status changed" in line), 4)
            self.assertEqual(h.info()["failures"], 0)

    def test_status_changed_without_a_subscriber_does_not_disturb_the_foreground(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            before = h.info()
            h.cmd("hub up")
            h.cmd("wifi down")
            after = h.info()
            self.assertEqual((after["fg_id"], after["failures"], after["presents"]), (before["fg_id"], 0, before["presents"]))

    def test_app_launched_while_hub_is_down_starts_offline(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_remote")
            self.assertEqual(h.info()["fg_id"], "t_remote")
            h.key("right")
            self.assertTrue(h.log_has("read ok=false error=offline"), h.logs)

    def test_unknown_method_returns_not_supported(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_unsupported")
            self.assertTrue(h.log_has("snapshot ok=false not_supported"), h.logs)
            self.assertTrue(h.log_has("rescue ok=false not_supported"), h.logs)      # app 沒辦法叫裝置進救援模式
            self.assertEqual(h.info()["fg_id"], "t_unsupported")
            self.assertEqual(h.info()["factory_calls"], 0)

    def test_app_cannot_bind_home_or_power(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_keys")
            line = [x for x in h.logs if "labels" in x][0]
            self.assertTrue(line.endswith("labels NEXT,PREV,VOL+,VOL-"), line)

    def test_where_conditions_match_like_the_hub(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_where")
            self.assertTrue(h.log_has("where screen=true huge=nil home=nil"), h.logs)

    def test_chinese_scene_reaches_the_panel(self):
        """app 的 Lua 字串（bytes）到節點核心要轉回 text、遮罩的 bits 要留著 bytes：一張含中文遮罩的畫面畫得出來。"""
        with SysHost() as h:
            h.cmd("start")
            before = h.info()
            h.cmd("launch t_hello")
            after = h.info()
            self.assertEqual(after["presents"], before["presents"] + 1)
            self.assertNotEqual(after["fb_sha"], before["fb_sha"])
            self.assertTrue(h.log_has("hello ready"))

    def test_tick_timers_run(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_tick")
            self.assertGreater(h.info()["wait_ms"], 0)
            for _ in range(3):
                h.step(1000)
            self.assertEqual([x for x in h.logs if "tick " in x][-1], "app t_tick: tick 3")

    def test_battery_subscription_gets_values(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_battery")
            self.assertTrue(h.log_has("battery 55"), h.logs)


class Limits(unittest.TestCase):
    def test_home_key_aborts_busy_app_within_one_turn(self):
        """app 卡在無窮迴圈、指令上限調到幾乎沒有上限：左鍵一下就停掉它回首頁（不算 app 的錯）。"""
        with SysHost("--instr-limit", "4000000000") as h:
            h.cmd("start")
            h.cmd("launch t_loop")
            t0 = time.time()
            h.send("race_home 200")
            h.send("key right click")
            h.read_until("done")
            h.read_until("done")
            self.assertLess(time.time() - t0, 5.0)
            inf = h.info()
            self.assertEqual(inf["fg_id"], "home")
            self.assertEqual(inf["notice"], "")
            self.assertEqual(inf["failures"], 0)
            h.key("right")
            h.touch(*TILE0)                            # 系統之後還活著
            self.assertEqual(h.info()["fg_id"], "about")

    def test_instr_limit_stops_app_and_shows_error_line(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_loop")
            t0 = time.time()
            h.key("right")
            self.assertLess(time.time() - t0, 10.0)
            inf = h.info()
            self.assertEqual(inf["fg_id"], "home")
            self.assertIn("『無窮迴圈』停下來了", inf["notice"])
            self.assertIn("指令", inf["notice"])
            self.assertEqual(inf["failures"], 1)
            self.assertTrue(h.log_has("app t_loop stopped"))
            h.key("right")
            h.touch(*TILE0)
            self.assertEqual(h.info()["fg_id"], "about")

    def test_pcall_cannot_swallow_the_instruction_limit(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_pcall")
            t0 = time.time()
            h.key("right")
            self.assertLess(time.time() - t0, 20.0)
            self.assertEqual(h.info()["fg_id"], "home")
            self.assertIn("停下來了", h.info()["notice"])

    def test_app_memory_bomb_returns_home_with_error_line(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_bomb")
            h.key("right")
            inf = h.info()
            self.assertEqual(inf["fg_id"], "home")
            self.assertIn("『記憶體炸彈』停下來了", inf["notice"])
            self.assertIn("記憶體", inf["notice"])
            h.key("right")
            h.touch(*TILE0)
            self.assertEqual(h.info()["fg_id"], "about")

    def test_home_key_clears_the_error_line(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_bomb")
            h.key("right")
            self.assertNotEqual(h.info()["notice"], "")
            h.key("left")
            self.assertEqual(h.info()["notice"], "")


class Keys(unittest.TestCase):
    def test_volume_keys_page_by_default(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_keys")
            h.key("vol_up")
            h.key("vol_down")
            h.key("middle")
            h.key("right")
            events = [x for x in h.logs if " key " in x]
            self.assertEqual([e.split("key ")[1] for e in events], ["NEXT click", "PREV click", "PREV click", "NEXT click"])

    def test_left_key_never_reaches_the_app(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_keys")
            for code in ("down", "long", "up"):
                h.key("left", code)
            self.assertFalse([x for x in h.logs if " key " in x])
            self.assertEqual(h.info()["fg_id"], "home")            # 長按是通知那一片（首頁的第一片），不是回首頁那一片；app 看不到這顆鍵
            self.assertTrue(h.log_has("pivot start panel=notify"), h.logs)

    def test_long_press_on_the_cover_keys_has_no_global_extras(self):
        """中鍵與右鍵只有全域的上一頁／下一頁：長按不再「跳到第一頁」或「連續翻頁」（細節操作留給 app 自己定義）。"""
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_keys")
            h.key("right", "down")
            h.key("right", "long")
            h.step(5000)
            seq = [e.split("key ")[1] for e in h.logs if " key " in e]
            self.assertEqual(seq, ["NEXT down", "NEXT long"])         # 之後沒有自動重複的 click
            h.key("right", "up")
            h.step(3000)
            seq = [e.split("key ")[1] for e in h.logs if " key " in e]
            self.assertEqual(seq, ["NEXT down", "NEXT long", "NEXT up"])
            self.assertEqual(h.info()["wait_ms"], -1)                 # 沒有任何計時要等（不再有連續翻頁的計時）

    def test_side_key_is_the_personal_assistant_not_a_refresh(self):
        """側上鍵固定打開個人助理：不再整頁刷新，也不再送給 app。"""
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            before = h.info()
            h.key("side")
            inf = h.info()
            self.assertEqual((inf["full_refreshes"], inf["full"]), (before["full_refreshes"], before["full"]))   # 沒有全刷
            self.assertFalse(h.log_has("side click"))                                                         # app 看不到這顆鍵
            self.assertEqual(inf["fg_id"], "assistant")                                                       # 測試版模擬帶了假的個人助理

    def test_side_key_with_no_assistant_installed_does_nothing_but_log(self):
        with SysHost(shots=True) as h:                                   # shots 版只有正式的系統 app（沒有 assistant）
            h.cmd("start")
            h.cmd("launch about")
            before = h.info()
            mark = len(h.events)
            h.key("side")
            h.key("side", "long")
            inf = h.info()
            self.assertEqual((inf["fg_kind"], inf["fg_id"]), (before["fg_kind"], before["fg_id"]))            # 前景沒變
            self.assertEqual((inf["presents"], inf["full"], inf["partial"], inf["full_refreshes"]),
                             (before["presents"], before["full"], before["partial"], before["full_refreshes"]))   # 不刷畫面
            self.assertTrue(any("assistant key: no assistant app" in e.get("line", "") for e in h.events[mark:]), h.logs)

    def test_side_key_does_not_reach_a_remote_app(self):
        with SysHost(shots=True) as h:
            h.cmd("start")
            scene = {"background": "white", "elements": [{"kind": "rect", "x": 20, "y": 20, "w": 200, "h": 80, "color": "black", "filled": True}]}
            h.cmd("remote_show " + cbor.dumps(scene).hex())
            h.cmd("launch ~remote")
            h.key("side")
            self.assertEqual(h.info()["fg_id"], "~remote")


class RemoteApp(unittest.TestCase):
    def test_remote_scene_stashed_until_opened(self):
        with SysHost() as h:
            h.cmd("start")
            sha0 = h.info()["fb_sha"]
            ev = [e for e in h.cmd("remote_show " + cbor.dumps(SCENE).hex()) if e["event"] == "remote_show"][0]
            self.assertEqual(ev["stashed"], 1)
            inf = h.info()
            self.assertEqual((inf["stash"], inf["fb_sha"]), (1, sha0))          # 照收、不畫
            h.cmd("launch ~remote")
            inf = h.info()
            self.assertEqual((inf["fg_kind"], inf["fg_id"]), (2, "~remote"))
            self.assertNotEqual(inf["fb_sha"], sha0)
            ev = [e for e in h.cmd("remote_show " + cbor.dumps(SCENE).hex()) if e["event"] == "remote_show"][0]
            self.assertEqual(ev["stashed"], 0)                                # 前景是遠端 app：直接畫
            h.key("left")
            self.assertEqual(h.info()["fg_id"], "home")


class Rescue(unittest.TestCase):
    def test_rescue_combo_calls_boot_factory_once(self):
        with SysHost() as h:
            h.cmd("start")
            h.key("vol_down", "down")
            h.step(4000)
            self.assertEqual(h.info()["factory_calls"], 0)
            h.step(1100)
            inf = h.info()
            self.assertEqual((inf["factory_calls"], inf["restarts"], inf["rescues"]), (1, 1, 1))
            h.step(6000)
            self.assertEqual(h.info()["factory_calls"], 1)                     # 只做一次

    def test_rescue_needs_five_seconds_of_holding(self):
        with SysHost() as h:
            h.cmd("start")
            h.key("vol_down", "down")
            h.step(3000)
            h.key("vol_down", "up")
            h.step(6000)
            self.assertEqual(h.info()["factory_calls"], 0)

    def test_rescue_window_is_the_first_five_seconds(self):
        with SysHost() as h:
            h.cmd("start")
            h.step(6000)
            h.key("vol_down", "down")
            h.step(6000)
            self.assertEqual(h.info()["factory_calls"], 0)

    def test_failed_rescue_is_reported_not_fatal(self):
        with SysHost("--factory", "fail") as h:
            h.cmd("start")
            h.key("vol_down", "down")
            h.step(5100)
            inf = h.info()
            self.assertEqual((inf["factory_calls"], inf["restarts"]), (1, 0))
            h.key("left")                                                       # 回得到首頁
            self.assertEqual(h.info()["fg_id"], "home")


class RescueWhileLocked(unittest.TestCase):
    """The rescue combo works on a locked boot too (deep sleep wake and crash boots are locked): the lock does not stand in front of it, and it is judged in one place (rescue.c)."""

    def locked_boot(self, h, kind="deep_sleep"):
        h.cmd("boot " + kind)
        h.reboot()
        self.assertEqual((h.info()["fg_id"], h.info()["standby"]), ("standby", 1))

    def test_holding_volume_down_for_five_seconds_after_a_locked_boot_enters_rescue(self):
        for kind in ("deep_sleep", "crash", "unknown"):
            with self.subTest(kind=kind), SysHost() as h:
                self.locked_boot(h, kind)
                h.key("vol_down", "down")
                h.step(4000)
                self.assertEqual(h.info()["factory_calls"], 0)
                h.step(1100)
                inf = h.info()
                self.assertEqual((inf["factory_calls"], inf["restarts"], inf["rescues"]), (1, 1, 1))

    def test_a_locked_boot_still_ignores_the_key_itself(self):
        with SysHost() as h:
            self.locked_boot(h)
            h.key("vol_down", "down")
            h.key("vol_down", "up")
            h.key("vol_down", "click")
            inf = h.info()
            self.assertEqual((inf["fg_id"], inf["standby"], inf["rescues"]), ("standby", 1, 0))     # a short press is no rescue and no unlock

    def test_released_before_five_seconds_or_pressed_after_the_window_does_not_rescue(self):
        with SysHost() as h:
            self.locked_boot(h)
            h.key("vol_down", "down")
            h.step(3000)
            h.key("vol_down", "up")
            h.step(6000)
            self.assertEqual(h.info()["factory_calls"], 0)
        with SysHost() as h:
            self.locked_boot(h)
            h.step(6000)
            h.key("vol_down", "down")
            h.step(6000)
            self.assertEqual(h.info()["factory_calls"], 0)

    def test_pressed_in_normal_use_never_rescues_locked_or_unlocked(self):
        with SysHost() as h:
            h.cmd("start")
            h.step(60000)
            h.key("vol_down", "down")
            h.step(10000)
            self.assertEqual(h.info()["factory_calls"], 0)                  # unlocked, long after boot
            h.key("vol_down", "up")
            h.cmd("lock_request")
            h.key("vol_down", "down")
            h.step(10000)
            self.assertEqual(h.info()["factory_calls"], 0)                  # locked, long after boot

    def test_the_rescue_is_judged_in_one_place_before_the_lock_rule(self):
        from tests.support import ROOT
        c = (ROOT / "firmware/ew_system/ew_system.c").read_text(encoding="utf-8")
        body = c[c.index("void ew_system_post_key("):c.index("void ew_system_post_touch(")]
        self.assertLess(body.index("ew_rescue_key("), body.index("if (locked(s))"))
        self.assertNotIn("vold_t", c)                                       # not in the input handler, not in the lock rule
        self.assertNotIn("RESCUE", c[c.index("static int locked("):c.index("void ew_system_post_key(")].replace("rescue combo", ""))
        for rel in ("fgapp.c", "ew_system.c", "keyroute.c", "lockscreen.c"):
            self.assertNotIn("node_request_rescue", (ROOT / "firmware/ew_system" / rel).read_text(encoding="utf-8"), rel)
        self.assertEqual((ROOT / "firmware/ew_system/rescue.c").read_text(encoding="utf-8").count("node_request_rescue"), 1)


if __name__ == "__main__":
    unittest.main()
