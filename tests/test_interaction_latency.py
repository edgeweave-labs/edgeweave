"""互動延遲的量測與「清殘影只搭真正的更新」（Metalio，2026-11-24）：系統層每次輸入造成面板刷新就寫一行 lat log（輸入、畫完、刷新開始、刷新結束的毫秒、原因、改變面積、殘影債），
並累計次數與摘要；節點核心沒有獨立的清殘影刷新：整頁只出現在大更新（搭便車）或碰到債到頂的格子的小更新。
假面板用 --epd-ms 模擬刷新要多久（局部 650 ms、整頁 1100 ms，數字來自真機的 epd 量測）：時鐘往前走，所以 total 看得到面板那段時間。"""
import re
import tempfile
import unittest
from pathlib import Path

from tests.support_sys import SysHost

PARTIAL_MS, FULL_MS = 650, 1100
TITLE = {"notify": (36, 60), "home": (100, 60), "apps": (165, 60)}


def lat_lines(h):
    return [l for l in h.logs if l.startswith("lat ") and not l.startswith("lat summary")]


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

    def test_a_summary_line_every_twenty_interactions_and_the_counters_in_info(self):
        h = self.host()
        names = ["notify", "home", "apps", "home"]
        for i in range(40):
            h.touch(*TITLE[names[i % 4]])
            h.step(2500)
        summaries = [l for l in h.logs if l.startswith("lat summary")]
        self.assertEqual(len(summaries), 2)
        f = parse(summaries[-1])
        self.assertEqual((int(f["inputs"]), int(f["full_in_use"])), (40, 0))
        inf = h.info()
        self.assertEqual((inf["lat_inputs"], inf["lat_full_in_use"]), (40, 0))
        self.assertGreaterEqual(inf["lat_max_ms"], PARTIAL_MS)
        self.assertEqual(inf["lat_partial"] + inf["lat_full"], inf["lat_inputs"])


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
            self.assertEqual(inf["lat_max_ms"], FULL_MS)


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
