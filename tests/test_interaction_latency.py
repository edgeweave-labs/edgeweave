"""互動延遲的量測與「清殘影只搭真正的更新」（Metalio，2026-11-24）：系統層每次輸入造成面板刷新就寫一行 lat log（輸入、畫完、刷新開始、刷新結束的毫秒、原因、改變面積、殘影債），
並把同一組時間點記進直方圖累計器（電源紀錄的 lat；取走與歸零見 Telemetry）；節點核心沒有獨立的清殘影刷新：整頁只出現在大更新（搭便車）或碰到債到頂的格子的小更新。
假面板用 --epd-ms 模擬刷新要多久（局部 650 ms、整頁 1100 ms，數字來自真機的 epd 量測）：時鐘往前走，所以 total 看得到面板那段時間。"""
import re
import tempfile
import unittest
from pathlib import Path

import contract
from tests.support_sys import SysHost

PARTIAL_MS, FULL_MS = 650, 1100
TITLE = {"notify": (36, 60), "home": (100, 60), "apps": (165, 60)}


def lat_lines(h):
    return [l for l in h.logs if l.startswith("lat ")]


def parse(line):
    return {k: v for k, v in re.findall(r"(\w+)=(\S+)", line)}


def presents(events):
    return [e for e in events if e["event"] == "present"]


class Latency(unittest.TestCase):
    def host(self, **kw):
        h = SysHost("--epd-ms", str(PARTIAL_MS), str(FULL_MS), shots=True, **kw)
        self.addCleanup(h.close)
        h.cmd("start")
        return h

    def test_every_interaction_that_paints_writes_one_lat_line(self):
        h = self.host()
        h.step(5000)
        n0 = len(lat_lines(h))
        h.touch(*TITLE["apps"])
        lines = lat_lines(h)[n0:]
        self.assertEqual(len(lines), 1, lines)
        f = parse(lines[0])
        self.assertEqual((f["kind"], f["mode"], f["why"]), ("tap", "partial", "partial"))
        t_in, drawn, start, end = (int(f[k]) for k in ("in", "drawn", "epd_start", "epd_end"))
        self.assertLessEqual(t_in, drawn)                                    # 輸入 → 畫完 → 刷新開始 → 刷新結束，依序
        self.assertLessEqual(drawn, start)
        self.assertEqual(end - start, PARTIAL_MS)                            # 刷新那段是面板的時間
        self.assertEqual(int(f["total"]), end - t_in)

    def test_taps_that_paint_nothing_write_nothing(self):
        h = self.host()
        h.step(5000)
        h.key("vol_down")                                                    # 換到最左邊的一片（通知）
        n0, i0 = len(lat_lines(h)), h.info()["lat_inputs"]
        h.touch(240, 500)                                                    # 空白處：沒有畫面變化
        h.key("vol_down")                                                    # 最左邊的一片再往前：不換片、不刷新
        self.assertEqual((len(lat_lines(h)), h.info()["lat_inputs"]), (n0, i0))

    def test_a_swipe_is_logged_as_a_swipe_and_a_key_as_a_key(self):
        h = self.host()
        h.step(5000)
        h.touch(400, 400, "down")
        h.touch(300, 400, "move")
        h.touch(250, 405, "move")
        h.touch(250, 405, "up")
        h.key("vol_down")
        kinds = [parse(l)["kind"] for l in lat_lines(h)[-2:]]
        self.assertEqual(kinds, ["swipe", "key"])

    def test_there_is_no_summary_line_and_the_counters_in_info_still_add_up(self):
        """20 次一行的摘要拿掉了（health 的表取代它）；ew_system_info 的次數仍然在。"""
        h = self.host()
        names = ["notify", "home", "apps", "home"]
        for i in range(40):
            h.touch(*TITLE[names[i % 4]])
            h.step(2500)
        self.assertEqual([l for l in h.logs if l.startswith("lat summary")], [])
        self.assertEqual(len(lat_lines(h)), 40)
        inf = h.info()
        self.assertEqual((inf["lat_inputs"], inf["lat_full_in_use"]), (40, 0))
        self.assertEqual(inf["lat_partial"] + inf["lat_full"], inf["lat_inputs"])


KNOB, SLIDER_Y, SLIDER_END = 64, 700, 370        # 鎖定畫面的滑桿：滑塊中心、軌道正中的 y、拖到軌道的 85％（tests/test_sys_home.py 同一組數字）


def count(stat):
    return sum(stat["hist"])


class Telemetry(unittest.TestCase):
    """電源紀錄的 lat：同一組時間點進直方圖，woke 送出之後才歸零。"""

    def host(self, **kw):
        h = SysHost("--epd-ms", str(PARTIAL_MS), str(FULL_MS), shots=True, **kw)
        self.addCleanup(h.close)
        h.cmd("start")
        h.step(5000)
        return h

    def test_a_tap_lands_in_the_histogram_with_the_three_phases_of_its_lat_line(self):
        h = self.host()
        h.touch(*TITLE["apps"])
        f = parse(lat_lines(h)[-1])
        rec = h.lat_take()
        self.assertEqual(sorted(rec), [("tap", "draw"), ("tap", "epd"), ("tap", "queue")])
        phases = {"draw": int(f["drawn"]) - int(f["in"]), "queue": int(f["epd_start"]) - int(f["drawn"]), "epd": int(f["epd_end"]) - int(f["epd_start"])}
        for phase, ms in phases.items():
            st = rec[("tap", phase)]
            self.assertEqual((count(st), st["max"]), (1, ms), phase)
        self.assertEqual(rec[("tap", "epd")]["hist"].index(1), sum(1 for b in contract.base()["latency"]["bounds_ms"] if PARTIAL_MS >= b))   # 650 ms 落在它的桶

    def test_the_kinds_are_tap_key_swipe_and_unlock(self):
        h = self.host()
        h.touch(*TITLE["apps"])                                              # tap
        h.step(2500)
        h.key("vol_down")                                                    # key
        h.step(2500)
        h.touch(400, 400, "down")                                            # swipe：一次往左的拖曳（首頁換片）
        h.touch(300, 400, "move")
        h.touch(250, 405, "move")
        h.touch(250, 405, "up")
        h.step(2500)
        h.cmd("lock_request")
        h.step(2500)
        h.lat_take()
        h.lat_commit()                                                       # 進待機的那一刷不算互動；從乾淨的狀態開始數解鎖
        h.touch(KNOB, SLIDER_Y, "down")
        for i in range(1, 6):
            h.touch(KNOB + (SLIDER_END - KNOB) * i // 5, SLIDER_Y, "move")
        h.touch(SLIDER_END, SLIDER_Y, "up")
        h.step(2500)
        rec = h.lat_take()
        self.assertEqual({k for k, _ in rec}, {"unlock"}, [l for l in lat_lines(h)][-3:])
        self.assertEqual(count(rec[("unlock", "epd")]), 1)
        kinds = [parse(l)["kind"] for l in lat_lines(h)]
        self.assertEqual(kinds[:3], ["tap", "key", "swipe"])
        self.assertEqual(kinds[-1], "unlock")

    def test_a_touch_on_the_lock_screen_that_does_not_unlock_paints_and_records_nothing(self):
        h = self.host()
        h.cmd("lock_request")
        h.step(2500)
        h.lat_take()
        h.lat_commit()
        h.touch(240, 300)                                                    # 鎖定畫面上別處的輕點：吃掉
        h.touch(KNOB, SLIDER_Y, "down")                                      # 滑桿拖得不夠遠：不解鎖
        h.touch(KNOB + 30, SLIDER_Y, "move")
        h.touch(KNOB + 30, SLIDER_Y, "up")
        self.assertEqual(h.lat_take(), {})

    def test_nothing_is_dropped_until_the_report_is_sent_and_nothing_is_counted_twice(self):
        h = self.host()
        h.touch(*TITLE["apps"])
        h.step(2500)
        first = h.lat_take()
        self.assertEqual(count(first[("tap", "epd")]), 1)
        h.touch(*TITLE["home"])                                              # 上一份沒有送成功（沒有 commit）：下一份連同新量的一起
        h.step(2500)
        again = h.lat_take()
        self.assertEqual(count(again[("tap", "epd")]), 2)
        h.lat_commit()                                                       # 送出了：歸零
        self.assertEqual(h.lat_take(), {})
        h.touch(*TITLE["apps"])
        self.assertEqual(count(h.lat_take()[("tap", "epd")]), 1)             # 之後只有新量的

    def test_an_interaction_during_the_report_is_not_lost_by_the_commit(self):
        h = self.host()
        h.touch(*TITLE["apps"])
        h.step(2500)
        h.lat_take()                                                         # 取走（woke 在送）
        h.touch(*TITLE["home"])                                              # 送的時候又有一次互動
        h.step(2500)
        h.lat_commit()                                                       # 送出之後歸零：只清掉取走的那一份
        self.assertEqual(count(h.lat_take()[("tap", "epd")]), 1)

    def test_interactions_that_paint_nothing_are_not_recorded(self):
        h = self.host()
        h.key("vol_down")
        h.lat_take()
        h.lat_commit()
        h.touch(240, 500)                                                    # 空白處
        h.key("vol_down")                                                    # 最左邊再往前
        self.assertEqual(h.lat_take(), {})


class OnlyRealUpdatesRefreshThePanel(unittest.TestCase):
    def test_every_full_refresh_in_a_burst_of_panel_switches_is_the_content_change_itself(self):
        """十次切面板：債還不到 ghost_low（整格互換兩次）時都是局部，到了的那一次搭便車整頁（快速），洗完又從頭；每次輸入一次刷新，整頁都是 why＝piggyback，沒有多出來的閃，使用者不動之後也不會有整頁。"""
        with SysHost("--epd-ms", str(PARTIAL_MS), str(FULL_MS), shots=True) as h:
            h.cmd("start")
            h.step(5000)
            names = ["notify", "home", "apps", "home", "notify", "home", "apps", "home", "notify", "apps"]
            kinds = []
            for n in names:
                got = presents(h.touch(*TITLE[n]))
                h.step(300)
                self.assertEqual(len(got), 1, got)                                   # 一次輸入一次刷新
                kinds.append((got[0]["partial"], got[0]["fast"]))
            self.assertEqual(kinds, [(1, 0)] * 3 + [(0, 1)] + [(1, 0)] * 3 + [(0, 1)] + [(1, 0)] * 2)
            inf = h.info()
            self.assertEqual((inf["lat_inputs"], inf["lat_full"], inf["lat_full_in_use"]), (10, 2, 0))
            plans = [parse(l) for l in lat_lines(h)]
            self.assertEqual([f["why"] for f in plans if f["mode"] == "full_fast"], ["piggyback"] * 2)
            self.assertTrue(all(int(f["area"].rstrip("%")) >= 40 for f in plans), plans)     # 每一次都是大更新
            self.assertEqual([p for p in presents(h.step(600000)) if not p["partial"]], [])  # 欠著的債不會自己洗

    def test_the_longest_wait_a_user_sees_is_one_refresh_of_the_update_itself(self):
        """連續互動 30 下（每下隔 1 秒）：每一下輸入到畫完都只等自己那一次刷新（局部 650 ms 或搭便車的整頁 1100 ms），沒有另外穿插的整頁。"""
        with SysHost("--epd-ms", str(PARTIAL_MS), str(FULL_MS), shots=True) as h:
            h.cmd("start")
            h.step(5000)
            names = ["notify", "home", "apps", "home"]
            for i in range(30):
                h.touch(*TITLE[names[i % 4]])
                h.step(1000 - PARTIAL_MS)
            inf = h.info()
            self.assertEqual(inf["lat_inputs"], 30)
            self.assertEqual(inf["lat_partial"] + inf["lat_full"], 30)
            self.assertEqual(inf["lat_full_in_use"], 0)
            self.assertEqual(max(int(parse(l)["total"]) for l in lat_lines(h)), FULL_MS)


class SwipeOnlyForAppsThatAskForIt(unittest.TestCase):
    def test_swipe_is_a_data_point_of_the_touch_capability(self):
        import contract
        self.assertIn("swipe", contract.load()["capabilities"]["input.touch"]["data"])

    def test_an_app_that_did_not_subscribe_to_swipe_gets_every_touch_event_untouched(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            h.touch(400, 400, "down")
            h.touch(300, 400, "move")
            h.touch(200, 400, "move")
            h.touch(100, 400, "up")
            seen = [l for l in h.logs if "touch " in l]
            self.assertEqual(len(seen), 4, seen)                              # down、move、move、up 全部送到，沒有被判成滑動吃掉


if __name__ == "__main__":
    unittest.main()
