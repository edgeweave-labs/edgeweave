"""3.49 觸控回報拖曳（Touch Bar v2 的滑桿、清單、滑動確認要用）：每次接觸依序是 down、0 或多個 move、up，
位移小又短的接觸 up 之後另有 tap；move 節流；喚醒的那次接觸整段吃掉。
規則在 firmware/idf/lcd349/components/lcd_board/include/touch_stream.h（純函式，這裡用 gcc 編），
sim/touchstream.py 是同規則的 Python 版（模擬節點的 drag 用它），最後一組測試對同一串輸入逐筆比對兩邊。
"""
import random
import subprocess
import unittest
from pathlib import Path

from sim.touchstream import NAMES, TouchStream, drag_events
from tests.test_ble_followup import CompiledCase

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
FLAGS = ["-std=c11", "-Wall", "-Werror", "-I", str(LCD / "components" / "lcd_board" / "include")]

# 讀 stdin：「t contact x y」＝在 t（ms）餵一個樣本；「swallow」＝吃掉進行中的接觸。輸出每個事件一行「kind x y swallowed」。
DRIVER = r"""
#include <stdio.h>
#include <string.h>
#include "touch_stream.h"
int main(void) {
  ew_touch_stream s; ew_ts_init(&s);
  char w[16]; unsigned t; int c, x, y;
  while (scanf("%15s", w) == 1) {
    if (strcmp(w, "swallow") == 0) { ew_ts_swallow(&s); continue; }
    if (scanf("%u %d %d", &t, &c, &x) != 3 || scanf("%d", &y) != 1) return 2;
    for (;;) {
      ew_ts_event e;
      if (!ew_ts_poll(&s, c, x, y, t, &e)) break;
      printf("%d %d %d %d\n", e.kind, e.x, e.y, e.swallowed);
      if (!s.tap_pending) break;
    }
  }
  return 0;
}
"""


def lines(samples):
    """samples：(t, contact, x, y)（t 是絕對毫秒）或 'swallow'。"""
    return "".join(("swallow\n" if s == "swallow" else "s %d %d %d %d\n" % s) for s in samples)


class Base(CompiledCase):
    def c_events(self, samples):
        if not hasattr(self, "_exe"):
            src = self.d / "drv.c"
            src.write_text(DRIVER)
            self._exe = self.d / "drv"
            r = subprocess.run(["gcc"] + FLAGS + [str(src), "-o", str(self._exe)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([str(self._exe)], input=lines(samples), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [tuple(map(int, l.split())) for l in r.stdout.splitlines()]


def drag_samples(points, interval_ms, t0=1000, release_ms=20, release_n=10):
    out = [(t0 + i * interval_ms, 1, x, y) for i, (x, y) in enumerate(points)]
    t = t0 + len(points) * interval_ms
    out += [(t + i * release_ms, 0, 0, 0) for i in range(release_n)]
    return out


def kinds(evs):
    return [e[0] for e in evs]


class StreamRules(Base):
    def test_a_300px_straight_drag_every_10ms_is_throttled(self):
        pts = [(100 + 3 * i, 80) for i in range(101)]            # 300 px、1 秒、每 10 ms 一點
        evs = self.c_events(drag_samples(pts, 10))
        moves = [e for e in evs if e[0] == 3]
        self.assertEqual(kinds(evs)[0], 2)                         # down 在最前面
        self.assertEqual(kinds(evs)[-1], 4)                        # 沒有 tap：拖遠了
        self.assertLessEqual(len(moves), 1000 // 50)               # 最多 總時長/50
        self.assertGreaterEqual(len(moves), 15)                    # 但不是不送：拖曳要看得到
        self.assertEqual(evs[-1][1:3], (400, 80))                  # 沒送出的最後位置由 up 帶出去

    def test_moves_are_at_least_50ms_and_4px_apart(self):
        pts = [(100 + 5 * i, 80 + (i % 3)) for i in range(200)]
        samples = drag_samples(pts, 10)
        t_of = {}
        evs = self.c_events(samples)
        # 重算每個 move 的時間：move 是在某個樣本被回報，座標一樣的樣本就是它（直線座標不重複）
        for (t, c, x, y) in samples:
            t_of[(x, y)] = t
        prev = None
        for e in evs:
            if e[0] in (2, 3):
                cur = (t_of[(e[1], e[2])], e[1], e[2])
                if prev is not None:
                    self.assertGreaterEqual(cur[0] - prev[0], 50)
                    self.assertGreaterEqual((cur[1] - prev[1]) ** 2 + (cur[2] - prev[2]) ** 2, 16)
                prev = cur

    def test_a_tap_in_place_is_down_up_tap(self):
        evs = self.c_events(drag_samples([(300, 90)] * 6, 20))
        self.assertEqual([e[:3] for e in evs], [(2, 300, 90), (4, 300, 90), (1, 300, 90)])
        self.assertTrue(all(e[3] == 0 for e in evs))

    def test_a_100px_drag_has_no_tap(self):
        pts = [(100 + 5 * i, 80) for i in range(21)]
        self.assertNotIn(1, kinds(self.c_events(drag_samples(pts, 20))))

    def test_small_wobble_under_8px_still_taps_but_8px_does_not(self):
        self.assertEqual(kinds(self.c_events(drag_samples([(300, 90), (304, 92), (306, 90), (301, 90)], 20))), [2, 4, 1])
        self.assertNotIn(1, kinds(self.c_events(drag_samples([(300, 90), (308, 90), (300, 90)], 20))))   # 剛好 8 px

    def test_a_long_press_over_400ms_has_no_tap(self):
        self.assertEqual(kinds(self.c_events(drag_samples([(300, 90)] * 25, 20))), [2, 4])               # 480 ms

    def test_a_short_tap_under_400ms_taps(self):
        self.assertEqual(kinds(self.c_events(drag_samples([(300, 90)] * 19, 20))), [2, 4, 1])            # 360 ms

    def test_a_drag_that_comes_back_to_start_has_no_tap(self):
        pts = [(300, 90), (330, 90), (360, 90), (330, 90), (300, 90)]
        self.assertNotIn(1, kinds(self.c_events(drag_samples(pts, 60))))                                 # 最大位移算整段

    def test_jitter_does_not_make_phantom_down_up_pairs(self):
        flicker = []
        t = 1000
        for _ in range(40):                                        # 有、沒有交替（每 50 ms）：去彈跳吃掉
            flicker += [(t, 1, 300, 90), (t + 50, 0, 0, 0)]
            t += 100
        flicker += [(t + i * 20, 0, 0, 0) for i in range(10)]
        self.assertEqual(kinds(self.c_events(flicker)), [2, 4])                                          # 一個 down、一個 up（接觸超過 400 ms 沒有 tap）

    def test_swallowed_contact_sends_no_move_or_tap_and_up_is_flagged(self):
        pts = [(300, 90)] * 3 + [(300 + 10 * i, 90) for i in range(1, 20)]
        samples = drag_samples(pts, 20)
        evs = self.c_events([samples[0], "swallow"] + samples[1:])
        self.assertEqual([e[0] for e in evs], [2, 4])
        self.assertEqual(evs[1][3], 1)                             # up 帶 swallowed，只給 touch_wake 用
        self.assertEqual(evs[0][3], 0)
        short = self.c_events([drag_samples([(300, 90)] * 6, 20)[0], "swallow"] + drag_samples([(300, 90)] * 6, 20)[1:])
        self.assertEqual([e[0] for e in short], [2, 4])            # 原地點一下也沒有 tap

    def test_the_contact_after_a_swallowed_one_is_normal(self):
        a = drag_samples([(300, 90)] * 6, 20, t0=1000)
        b = drag_samples([(200, 50)] * 6, 20, t0=3000)
        evs = self.c_events([a[0], "swallow"] + a[1:] + b)
        self.assertEqual([(e[0], e[3]) for e in evs], [(2, 0), (4, 1), (2, 0), (4, 0), (1, 0)])

    def test_swallow_with_no_contact_in_progress_does_nothing(self):
        evs = self.c_events(["swallow"] + drag_samples([(300, 90)] * 6, 20))
        self.assertEqual(kinds(evs), [2, 4, 1])

    def test_millisecond_clock_wrap_is_fine(self):
        evs = self.c_events(drag_samples([(100 + 6 * i, 80) for i in range(30)], 20, t0=4294966900))
        self.assertEqual(kinds(evs)[0], 2)
        self.assertEqual(kinds(evs)[-1], 4)
        self.assertGreater(kinds(evs).count(3), 5)


class SimMirrorsTheFirmware(Base):
    def py_events(self, samples):
        s = TouchStream()
        out = []
        for smp in samples:
            if smp == "swallow":
                s.swallow_contact()
                continue
            t, c, x, y = smp
            while True:
                r = s.poll(bool(c), x, y, t)
                if r is None:
                    break
                out.append((r[0], r[1], r[2], int(r[3])))
                if s.tap is None:
                    break
        return out

    def test_python_and_c_agree_on_random_contact_streams(self):
        rnd = random.Random(349)
        for _ in range(60):
            t, x, y, samples = rnd.randrange(0, 2 ** 32), 320, 86, []
            held = False
            for _ in range(rnd.randrange(30, 200)):
                t = (t + rnd.choice([5, 10, 20, 20, 20, 50, 130, 300])) & 0xFFFFFFFF
                held = rnd.random() < (0.85 if held else 0.25)
                x = max(0, min(639, x + rnd.randrange(-9, 10)))
                y = max(0, min(171, y + rnd.randrange(-4, 5)))
                samples.append((t, int(held), x, y))
                if rnd.random() < 0.03:
                    samples.append("swallow")
            self.assertEqual(self.py_events(samples), self.c_events(samples), samples)

    def test_sim_drag_matches_the_rules(self):
        ev = drag_events([(300, 90)] * 6, 20)
        self.assertEqual([e["kind"] for e in ev], ["down", "up", "tap"])
        ev = drag_events([(100 + 3 * i, 80) for i in range(101)], 10)
        self.assertEqual(ev[0]["kind"], "down")
        self.assertEqual(ev[-1], {"kind": "up", "x": 400, "y": 80})
        self.assertLessEqual([e["kind"] for e in ev].count("move"), 20)
        self.assertEqual(set(NAMES.values()), {"tap", "down", "move", "up"})


class WorstCaseRate(Base):
    def test_a_finger_circling_for_ten_seconds_stays_under_the_documented_rate(self):
        pts = [(320 + (i % 40) * 6, 86 + (i % 7) * 5) for i in range(1000)]     # 每 10 ms 都在動
        evs = self.c_events(drag_samples(pts, 10))
        self.assertLessEqual(kinds(evs).count(3), 10000 // 50)                    # move 最多每秒 20 個
        self.assertGreaterEqual(kinds(evs).count(3), 10000 // 50 - 5)             # 而且持續動時真的有到這個上限（報告裡的最壞數字）
        self.assertEqual(len(evs), kinds(evs).count(3) + 2)                       # 其餘只有 down、up（拖這麼遠沒有 tap）


if __name__ == "__main__":
    unittest.main()
