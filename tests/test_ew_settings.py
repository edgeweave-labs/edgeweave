"""設定（Metalio 第二波 T9）在裝置端的行為：edgeweave-sys-host（和韌體同一份 ew_system）上跑 sys.settings。

系統設定（按鍵、顯示、省電、通知）與 App 設定（app.toml 宣告）共用一套接口；值存持久的小設定（裝置上是 NVS），重開機還在。
tests/sysapps/t_settings 是測試用的 app（每一列觸控對應一個動作，見它的 main.lua）。
"""
import json
import unittest

from contract import cbor
from tests.support import ROOT
from tests.support_sys import SysHost
from tests.test_metalio_power import ENTER_STANDBY, STAY, policy

def Host(*opts, **kw):
    """有持久設定（kv）的模擬裝置：設定改了存得下來、reboot 之後還在。"""
    kw.setdefault("kv", True)
    return SysHost(*opts, **kw)


VECTORS = json.loads((ROOT / "tests" / "data" / "settings_vectors.json").read_text(encoding="utf-8"))
ROW = {"sort": (100, 50), "every_bad": (300, 50), "vol": (100, 150), "clear": (100, 250), "afterimage": (100, 350), "standby": (100, 450),
       "notify": (100, 550), "home": (100, 650), "reset": (100, 750), "other": (100, 850), "bogus": (100, 950), "info": (100, 1050),
       "perm": (100, 1150), "text_long": (100, 1250), "text_ok": (100, 1350), "open": (100, 1450), "side": (100, 1550), "keys": (100, 1650),
       "sync": (100, 1750), "sync_live": (100, 1850)}
MIN = 60000


def tap(h, name):
    # 觸控座標超出螢幕也照送：測試 app 只看 y 決定動作（螢幕 480x800，所以拆成 y 在 0..799 的範圍：用 y%100 保留列號）
    x, y = ROW[name]
    return h.touch(x, y)


def events(h, prefix):
    return [x for x in h.logs if x.startswith(prefix)]


class Vectors(unittest.TestCase):
    def test_c_and_python_agree_on_every_vector(self):
        """tests/data/settings_vectors.json：Python（hub/settingsdecl.py）的那一半在 test_settings_decl.py，這裡是裝置端 C 的那一半。"""
        with Host(fonts=False) as h:
            for v in VECTORS["cases"]:
                with self.subTest(v["name"]):
                    self.assertEqual(bool(h.check(v["decl"], v["value"])), v["ok"], v)


class AppSettings(unittest.TestCase):
    def test_defaults_and_plain_settings_reach_the_app(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            self.assertIn("app t_settings: settings sort=到期日 sound=true every=30 title=我的 legacy=keep", h.logs)

    def test_changing_setting_sends_event_to_running_app(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "sort")
            self.assertIn("app t_settings: set sort -> true nil", h.logs)
            ev = events(h, "app t_settings: settings event")
            self.assertEqual(ev, ["app t_settings: settings event sort=加入順序 sound=true every=30 title=我的 legacy=keep"])
            self.assertEqual(h.info()["failures"], 0)

    def test_values_persist_across_reboot_and_come_back_in_init(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "sort")
            tap(h, "text_ok")
            h.reboot()
            h.cmd("launch t_settings")
            self.assertIn("app t_settings: settings sort=加入順序 sound=true every=30 title=一二三 legacy=keep", h.logs)

    def test_reset_goes_back_to_the_declared_defaults(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "sort")
            tap(h, "reset")
            self.assertIn("app t_settings: reset -> true nil", h.logs)
            self.assertEqual(events(h, "app t_settings: settings event")[-1], "app t_settings: settings event sort=到期日 sound=true every=30 title=我的 legacy=keep")
            h.reboot()
            h.cmd("launch t_settings")
            self.assertEqual(events(h, "app t_settings: settings sort=")[-1].split("settings ")[1], "sort=到期日 sound=true every=30 title=我的 legacy=keep")

    def test_invalid_values_are_refused_with_a_reason_and_change_nothing(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "every_bad")
            tap(h, "text_long")
            tap(h, "perm")
            lines = [x for x in h.logs if "-> false" in x]
            self.assertTrue(any("set every -> false" in x and "不在範圍內" in x for x in lines), lines)
            self.assertTrue(any("set text -> false" in x and "太長" in x for x in lines), lines)
            self.assertFalse(events(h, "app t_settings: settings event"))      # 沒有改成就沒有事件

    def test_item_list_carries_current_value_default_and_home(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "sort")
            tap(h, "home")
            tap(h, "info")
            self.assertIn("app t_settings: item sort choice value=加入順序 default=到期日", h.logs)
            self.assertIn("app t_settings: item sound toggle value=true default=true", h.logs)
            self.assertIn("app t_settings: item every number value=30 default=30", h.logs)
            self.assertIn("app t_settings: item title text value=我的 default=我的", h.logs)
            line = [x for x in h.logs if x.startswith("app t_settings: app items=")][0]
            self.assertIn("items=4 home=true tag=內建", line)           # 舊寫法的 legacy_plain 不在清單裡

    def test_permissions_are_read_only(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "info")
            line = [x for x in h.logs if x.startswith("app t_settings: app items=")][0]
            self.assertIn("perms=連網路=用不到,發通知=用不到,控制其他裝置=用不到", line)
            tap(h, "perm")                                           # 想把權限當設定改：沒有這項宣告
            self.assertTrue(any("set perm -> false" in x for x in h.logs), h.logs)

    def test_ordinary_app_touches_only_its_own_settings(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings_user")
            self.assertIn("app t_settings_user: own -> true nil", h.logs)
            for tag in ("other", "system", "read other"):
                line = [x for x in h.logs if x.startswith("app t_settings_user: %s ->" % tag)][0]
                self.assertIn("-> false denied", line, line)
            self.assertIn("app t_settings_user: read own -> true items=1", h.logs)

    def test_system_app_can_touch_other_apps_but_only_declared_keys(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "other")
            line = [x for x in h.logs if x.startswith("app t_settings: set other")][0]
            self.assertIn("沒有宣告", line)

    def test_stale_or_corrupt_stored_values_fall_back_to_defaults(self):
        """存的值每次都重新驗證：宣告換了、或存的東西壞了，就當作沒改過，不會把壞值交給 app。"""
        with Host(fonts=False) as h:
            h.cmd("start")
            bad = cbor.dumps({"sort": "已經不存在的選項", "every": 7000, "title": 5, "sound": False})
            h.kv_put("app", "t_settings", bad)
            h.cmd("launch t_settings")
            self.assertIn("app t_settings: settings sort=到期日 sound=false every=30 title=我的 legacy=keep", h.logs)
            h.kv_put("app", "t_settings", b"\xff\xff garbage")
            h.cmd("launch t_settings")
            self.assertEqual(events(h, "app t_settings: settings sort=")[-1].split("settings ")[1], "sort=到期日 sound=true every=30 title=我的 legacy=keep")

    def test_without_persistent_storage_the_change_is_refused_honestly(self):
        with SysHost(fonts=False) as h:                          # 沒有 --kv＝沒有持久的小設定
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "sort")
            self.assertTrue(any("set sort -> false" in x and "存不" in x for x in h.logs), h.logs)


class SystemSettings(unittest.TestCase):
    def test_defaults(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            inf = h.info()
            self.assertEqual(inf["sysset"], [0, 1, 1, 1, 0])
            self.assertEqual((inf["standby_min"], inf["ghost_scale_pct"], inf["ghost_low"], inf["ghost_hard"]), (3, 100, 512, 1024))

    def test_volume_key_setting_changes_routing(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "vol")
            self.assertIn("app t_settings: set vol -> true nil", h.logs)
            h.cmd("launch t_keys")
            h.key("vol_up")
            h.key("vol_down")
            h.key("middle")
            events_ = [x.split("key ")[1] for x in h.logs if " key " in x]
            self.assertEqual(events_, ["VOL+ click", "VOL- click", "PREV click"])      # 音量鍵變成 app 自己的鍵；中鍵照舊

    def test_there_is_no_side_key_setting_any_more(self):
        """側上鍵固定是個人助理：系統設定裡沒有「side」這一項，要設它就被拒絕、什麼都不變。"""
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "keys")
            self.assertIn("app t_settings: system keys vol,afterimage,standby,sync,notify", h.logs)
            tap(h, "side")
            self.assertTrue(any("set side -> false" in x for x in h.logs), h.logs)
            self.assertEqual(h.info()["sysset"], [0, 1, 1, 1, 0])

    def test_clear_afterimage_button_does_one_full_refresh(self):
        """設定頁的「清除殘影」：點一下做一次整頁刷新（FULL）；其他時候不會。"""
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            before = h.info()
            tap(h, "clear")
            self.assertIn("app t_settings: clear afterimage -> true nil", h.logs)
            after = h.info()
            self.assertEqual(after["full_refreshes"], before["full_refreshes"] + 1)
            self.assertEqual(after["full"], before["full"] + 1)
            self.assertEqual(after["ghost_scale_pct"], before["ghost_scale_pct"])   # 自動清殘影的設定不動
            h.step(1000)
            self.assertEqual(h.info()["full"], after["full"])                       # 只有一次

    def test_clear_afterimage_is_for_system_apps_only(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            before = h.info()["full_refreshes"]
            h.touch(5, 5)
            self.assertEqual(h.info()["full_refreshes"], before)

    def test_standby_minutes_setting_reaches_power_policy(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            self.assertEqual(h.info()["standby_min"], 3)
            tap(h, "standby")
            m = h.info()["standby_min"]
            self.assertEqual(m, 10)
            # 電源迴圈把這個數字交給電源政策：10 分鐘前不待機、滿 10 分鐘就待機
            self.assertEqual(policy(idle_ms=10 * MIN - 1, standby_min=m)[0], STAY)
            self.assertEqual(policy(idle_ms=10 * MIN, standby_min=m)[0], ENTER_STANDBY)

    def test_afterimage_setting_scales_the_ghost_debt_thresholds(self):
        """殘影清除 少／平衡／多＝殘影債門檻的 200／100／50％（不是次數）：同樣的互動，「多」整頁洗得更勤；兩個門檻一起縮放。"""
        def pattern(h, n=30):
            h.cmd("launch t_blink")
            before = h.info()
            for _ in range(n):
                h.touch(5, 5)
                h.step(100)
            after = h.info()
            return after["full"] - before["full"], after["partial"] - before["partial"]

        with Host(fonts=False) as h:
            h.cmd("start")
            inf = h.info()
            self.assertEqual((inf["ghost_scale_pct"], inf["ghost_low"], inf["ghost_hard"]), (100, 512, 1024))       # 預設「平衡」＝板子的初值
            full_a, part_a = pattern(h)
            h.cmd("launch t_settings")
            tap(h, "afterimage")
            inf = h.info()
            self.assertEqual((inf["ghost_scale_pct"], inf["ghost_low"], inf["ghost_hard"]), (50, 256, 512))           # 「多」
            full_b, part_b = pattern(h)
            self.assertGreater(full_b, full_a)
            self.assertEqual(full_a + part_a, full_b + part_b)                                                      # 每一下互動還是一次刷新，只是多了幾次整頁

    def test_the_three_afterimage_options_scale_both_thresholds_by_200_100_and_50_percent(self):
        for option, want in ((0, (200, 1024, 2048)), (1, (100, 512, 1024)), (2, (50, 256, 512))):          # 少、平衡、多
            with Host(fonts=False) as h:
                h.kv_put("sys", "set", cbor.dumps({"afterimage": option}))
                h.reboot()
                inf = h.info()
                self.assertEqual((inf["sysset"][1], inf["ghost_scale_pct"], inf["ghost_low"], inf["ghost_hard"]), (option,) + want, option)

    def test_settings_survive_reboot_and_are_applied_at_boot(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            for name in ("vol", "afterimage", "standby", "notify"):
                tap(h, name)
            self.assertEqual(h.info()["sysset"], [1, 2, 2, 1, 1])
            h.reboot()
            inf = h.info()
            self.assertEqual(inf["sysset"], [1, 2, 2, 1, 1])
            self.assertEqual((inf["standby_min"], inf["ghost_scale_pct"], inf["ghost_low"], inf["ghost_hard"]), (10, 50, 256, 512))

    def test_unknown_value_is_refused_and_changes_nothing(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            h.cmd("launch t_settings")
            tap(h, "bogus")
            self.assertTrue(any("set bogus -> false" in x for x in h.logs), h.logs)
            self.assertEqual(h.info()["sysset"], [0, 1, 1, 1, 0])

    def test_corrupt_stored_system_settings_fall_back_to_defaults(self):
        with Host(fonts=False) as h:
            h.kv_put("sys", "set", cbor.dumps({"vol": 9, "side": "x", "standby": 2}))
            h.reboot()
            self.assertEqual(h.info()["sysset"], [0, 1, 2, 1, 0])                # 不合的丟掉、合的留下

    def test_an_old_side_value_in_storage_is_ignored_without_error(self):
        """舊版把「側上鍵」存成 side（0＝重新整理、1＝打開通知）：讀到時忽略，其他設定照讀，側上鍵照樣是個人助理，下一次存檔就不再寫它。"""
        for old in (0, 1, "打開通知"):
            with Host(fonts=False) as h:
                h.kv_put("sys", "set", cbor.dumps({"vol": 1, "side": old, "afterimage": 2}))
                h.reboot()
                inf = h.info()
                self.assertEqual((inf["sysset"], inf["failures"]), ([1, 2, 1, 1, 0], 0), old)
                h.key("side")
                self.assertEqual(h.info()["fg_id"], "assistant", old)               # 不論舊值是什麼：側上鍵都是個人助理
                h.cmd("launch t_settings")
                tap(h, "standby")                                                    # 存一次檔：照常成功
                self.assertEqual(h.info()["sysset"], [1, 2, 2, 1, 0])
                h.reboot()
                self.assertEqual(h.info()["sysset"], [1, 2, 2, 1, 0])

    def test_an_old_side_value_does_not_matter_when_no_assistant_is_installed(self):
        with Host(fonts=False, shots=True) as h:
            h.kv_put("sys", "set", cbor.dumps({"side": 1}))
            h.reboot()
            h.cmd("launch about")
            h.key("side")
            inf = h.info()
            self.assertEqual((inf["fg_id"], inf["failures"], inf["sysset"]), ("about", 0, [0, 1, 1, 1, 0]))

    def test_a_missing_clock_does_not_break_settings(self):
        with Host(fonts=False) as h:
            h.clock(None)
            h.reboot()
            h.cmd("launch t_settings")
            tap(h, "info")
            self.assertIn("app t_settings: reboots24 -1", h.logs)


class Reboots24h(unittest.TestCase):
    E0 = 1795500300

    def reboots(self, h):
        h.cmd("launch t_settings")
        tap(h, "info")
        return int([x for x in h.logs if x.startswith("app t_settings: reboots24 ")][-1].split()[-1])

    def test_counts_boots_in_the_last_24_hours_only(self):
        with Host(fonts=False) as h:
            h.cmd("start")                                # 開機（時鐘是好的，開機時就記下）
            self.assertEqual(self.reboots(h), 1)
            h.reboot()
            self.assertEqual(self.reboots(h), 2)
            h.clock(self.E0 + 25 * 3600)                  # 25 小時之後再開機：前兩次已經不算
            h.reboot()
            self.assertEqual(self.reboots(h), 1)
            h.clock(self.E0 + 26 * 3600)
            h.reboot()
            self.assertEqual(self.reboots(h), 2)

    def test_boot_before_the_clock_is_calibrated_is_noted_once_it_is(self):
        with Host(fonts=False) as h:
            h.clock(None)
            h.cmd("start")
            self.assertGreaterEqual(h.info()["wait_ms"], 0)       # 還在等時鐘，會再試（有上限，不空轉）
            h.clock(self.E0)
            h.step(11000)
            self.assertEqual(self.reboots(h), 1)

    def test_ring_is_bounded(self):
        with Host(fonts=False) as h:
            h.cmd("start")
            for _ in range(30):
                h.reboot()
            self.assertLessEqual(self.reboots(h), 16)


def _code(path):
    import re
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


class Wiring(unittest.TestCase):
    """韌體在主機上跑不了：設定的接線用原始碼釘住。"""
    IDF = ROOT / "firmware" / "idf"

    def test_settings_share_the_one_kv_with_widgets_and_are_never_erased(self):
        """持久存放只有一個主人：T8 的 kv（sys 分區的 FAT）；設定用 set.* 的鍵，不另開 NVS，也不清分區。"""
        c = _code(self.IDF / "common" / "ew_system_idf" / "ew_system_idf.c")
        for bad in ("nvs_", "esp_partition_erase", "esp_ota_", "esp_vfs_fat_spiflash_format"):
            self.assertNotIn(bad, c, "設定不能被清掉，也不碰 OTA／NVS：" + bad)
        sysc = _code(ROOT / "firmware" / "ew_system" / "prov_settings.c")
        self.assertIn('"set.%s.%s"', sysc)
        self.assertNotIn("kv_set", sysc)
        self.assertNotIn("nvs", sysc.lower())

    def test_power_loop_reads_the_standby_setting(self):
        c = _code(self.IDF / "metalio" / "main" / "power_main.cpp")
        self.assertIn("in.standby_min = system_standby_min();", c)

    def test_rescue_image_does_not_carry_the_settings(self):
        """救援映像只有 Wi-Fi、node_core、Molt 與救援畫面：系統層（含設定）只在主映像的分支裡編。"""
        cm = (self.IDF / "metalio" / "main" / "CMakeLists.txt").read_text(encoding="utf-8")
        rescue_branch, main_branch = cm.split("if(CONFIG_EW_RESCUE_IMAGE)")[1].split("else()")
        self.assertNotIn("system_main", rescue_branch)
        self.assertIn("system_main.cpp", main_branch)
        app_main = _code(self.IDF / "metalio" / "main" / "app_main.cpp")
        self.assertIn("#if !CONFIG_EW_RESCUE_IMAGE", app_main)
        self.assertNotIn("sys.settings", _code(self.IDF / "metalio" / "main" / "rescue_main.c"))

    def test_settings_are_a_local_capability_not_declared_to_the_hub(self):
        toml = (ROOT / "boards" / "metalio-e-ink4.toml").read_text(encoding="utf-8")
        self.assertNotIn("sys.settings", toml)


if __name__ == "__main__":
    unittest.main()
