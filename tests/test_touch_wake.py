"""2026-11-20 真機：owner 在觸控條點了三下之後，節點每約 2 秒跑一整輪 session（boot_id 每輪都換）持續好幾分鐘，板子沒重開機。
去彈跳只擋 120 ms 內的抖動；手指壓著或晶片斷斷續續回報時，每隔幾百毫秒就是一個「新的按下」，一輪結束立刻又被叫醒。
規則（firmware/idf/lcd349/main/touch_wake.h）：只有完整放開之後的新按下才叫醒一輪；一輪結束時還在按著或在抖就不能再開下一輪；
叫醒這一輪的 tap 由這一輪交給 app。

這裡把「觸控讀值 → 去彈跳 → 喚醒判斷 → 一輪（2 秒）」整條用 gcc 編的純函式模擬一遍，數喚醒了幾輪。舊行為（每個 tap 都叫醒、
只受 300 ms 間隔限制）在持續按壓或抖動時會一直開新的一輪，下面的測試在那種行為下會失敗。
"""
import re
import unittest
from pathlib import Path

from tests.test_ble_followup import CompiledCase

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
FLAGS = ["-std=c11", "-Wall", "-Werror", "-I", str(LCD / "main"), "-I", str(LCD / "components" / "lcd_board" / "include")]

# 模擬器：每 20 ms 讀一次觸控（contact 由 pattern 決定）。待命中新的按下（armed）→ 開一輪，這一輪 2000 ms，
# 期間照樣讀觸控並餵進同一個判斷（和 p_touch 一樣）；一輪結束回待命。old=1 時用舊規則（每個 tap 都叫醒）。
SIM = r"""
#include <stdio.h>
#include <stdlib.h>
#include "touch_replay.h"
#include "touch_stream.h"
#include "touch_wake.h"

static int pattern(int kind, unsigned t_ms) {
  switch (kind) {
    case 0: return t_ms >= 100;                              /* 按下之後一直壓著（晶片一直回報有接觸） */
    case 1: return t_ms >= 100 && ((t_ms / 150) % 2 == 0);   /* 抖動：150 ms 有、150 ms 沒有，一直持續 */
    case 2: return t_ms >= 100 && t_ms < 220;                /* 一次正常的點擊 */
    case 3: return (t_ms >= 100 && t_ms < 220) || (t_ms >= 6000 && t_ms < 6120); /* 兩次點擊，隔 6 秒 */
    case 4: return t_ms >= 100 && ((t_ms / 700) % 2 == 0);   /* 較慢的抖動：700 ms 有、700 ms 沒有 */
    default: return 0;
  }
}

int main(int argc, char **argv) {
  int kind = atoi(argv[1]), old = atoi(argv[2]), screen_on = atoi(argv[4]);
  unsigned total = (unsigned)atoi(argv[3]) * 1000u, delay = (unsigned)atoi(argv[5]);
  ew_touch_stream ts; ew_touch_wake tw; ew_touch_replay trb;
  unsigned t = 0, wakes = 0, cycle_until = 0, wake_at = 0, delivered = 0, n_seq = 0, replayed = 0, orphans = 0;
  int inside = 0, tap_ok = 0;                                /* app 看到的接觸狀態：up／move／tap 前面一定要有 down */
  char seq[64] = "";
  int in_cycle = 0, pending = 0;
  ew_ts_init(&ts); ew_tw_init(&tw); ew_trb_clear(&trb);
#define DELIVER(k) do { if ((k) == 2) { inside = 1; tap_ok = 0; } else if ((k) == 3) { if (!inside) orphans++; } \
    else if ((k) == 4) { if (!inside) orphans++; inside = 0; tap_ok = 1; } else { if (!tap_ok) orphans++; tap_ok = 0; } \
    delivered++; if (n_seq < 20) { seq[n_seq++] = (char)('0' + (k)); seq[n_seq] = 0; } } while (0)
  for (; t < total; t += 20) {
    ew_ts_event e;
    int k, x, y;
    if (in_cycle && t >= cycle_until) { in_cycle = 0; ew_trb_clear(&trb); }   /* 回待命：沒補完的不再補（和 p_wired_wait 一樣） */
    if (in_cycle) {                                                            /* p_touch：先吐收下的，再讀即時的 */
      if (ew_trb_pop(&trb, &k, &x, &y)) { replayed++; DELIVER(k); continue; }
      if (!ew_ts_poll(&ts, pattern(kind, t), 300, 90, t, &e)) continue;
      if (!old) (void)ew_tw_event(&tw, e.kind, t);
      if (!e.swallowed) DELIVER(e.kind);                     /* 跑一輪的過程中 node_core 輪詢到、交給 app 的事件 */
      continue;
    }
    if (ew_ts_poll(&ts, pattern(kind, t), 300, 90, t, &e)) {                  /* p_wired_wait */
      int fresh = old ? (e.kind == EW_TS_DOWN) : ew_tw_event(&tw, e.kind, t);
      if (e.kind == EW_TS_DOWN && fresh) {
        pending = 1; wake_at = t + delay;                    /* delay：喚醒間隔還沒到，這段時間的觸控都在待命中讀走 */
        if (!old) { if (screen_on) ew_trb_begin(&trb); else ew_ts_swallow(&ts); }
      } else if (e.kind == EW_TS_DOWN && !old) {
        ew_ts_swallow(&ts);                                  /* 不是叫醒的那次、也沒人收的 down（重按、抖動）：整段吃掉，免得一輪開起來後 app 收到沒有 down 的 up／tap */
      }
      if (!e.swallowed) ew_trb_feed(&trb, e.kind, e.x, e.y);
    }
    if (pending && t >= wake_at) { pending = 0; wakes++; in_cycle = 1; cycle_until = t + 2000u; }
  }
  printf("%u %u %s %u %u\n", wakes, delivered, seq[0] ? seq : "-", replayed, orphans);
  return 0;
}
"""


class TouchWakeSim(CompiledCase):
    def sim(self, kind, old=0, seconds=300, screen_on=0, delay=0):
        # 一個 exe 跑多個情境，所以在同一個暫存目錄重複編譯一次就好
        if not hasattr(self, "_exe"):
            from subprocess import run
            src = self.d / "sim.c"
            src.write_text(SIM)
            self._exe = self.d / "sim"
            r = run(["gcc"] + FLAGS + [str(src), "-o", str(self._exe)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        from subprocess import run
        r = run([str(self._exe), str(kind), str(old), str(seconds), str(screen_on), str(delay)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        w, d, seq, rep, orphans = r.stdout.split()
        if not old:                                                    # 舊規則本來就會有孤兒事件（那個測試保護的就是它不好）
            self.assertEqual(orphans, "0", "app 收到沒有 down 的 move／up／tap：%s" % r.stdout)
        self.replayed = int(rep)                                       # 其中有幾個是待命中收下、一輪開起來後補的
        return int(w), int(d), seq

    def test_held_down_touch_wakes_exactly_one_round(self):
        wakes, _, _ = self.sim(0)                                    # 壓著 5 分鐘
        self.assertEqual(wakes, 1)

    def test_jittering_touch_for_five_minutes_wakes_exactly_one_round(self):
        wakes, _, _ = self.sim(1)
        self.assertEqual(wakes, 1)
        wakes, _, _ = self.sim(4)                                    # 慢一點的抖動（700 ms 一次）也一樣
        self.assertEqual(wakes, 1)

    def test_old_rule_spins_on_the_same_inputs(self):
        # 舊規則（每個去彈跳後的 tap 都叫醒）：同樣的輸入不停開新的一輪＝這個測試保護的行為
        wakes, _, _ = self.sim(1, old=1)
        self.assertGreater(wakes, 50)
        wakes, _, _ = self.sim(4, old=1)
        self.assertGreater(wakes, 50)

    def test_a_clean_tap_wakes_one_round_and_the_round_gets_nothing(self):
        wakes, delivered, _ = self.sim(2, seconds=30)
        self.assertEqual(wakes, 1)
        self.assertEqual(delivered, 0)                            # 喚醒的接觸整段吃掉（down 給了喚醒、up 只讓追蹤知道放開、沒有 tap）

    def test_a_second_tap_after_a_full_release_wakes_again(self):
        wakes, delivered, _ = self.sim(3, seconds=30)
        self.assertEqual(wakes, 2)
        self.assertEqual(delivered, 0)                            # 兩次都是喚醒的接觸：都吃掉

    def test_screen_off_contact_delivers_nothing(self):
        for delay in (0, 800):
            w, d, seq = self.sim(2, seconds=30, screen_on=0, delay=delay)
            self.assertEqual((w, d, seq), (1, 0, "-"), delay)           # 喚醒了一輪，但 down／up／tap 一個都沒送
        w, d, seq = self.sim(3, seconds=30, screen_on=0)
        self.assertEqual((w, d, seq), (2, 0, "-"))
        w, d, seq = self.sim(0, seconds=30, screen_on=0)                # 壓著不放：整段也沒有
        self.assertEqual((w, d), (1, 0))

    def test_screen_on_contact_starts_the_round_and_is_delivered_in_order(self):
        for delay in (0, 200, 800):                                      # 喚醒間隔還沒到的那段時間，up、tap 都在待命中讀走：要先收著、依序補
            w, d, seq = self.sim(2, seconds=30, screen_on=1, delay=delay)
            self.assertEqual((w, seq), (1, "241"), delay)                # down(2)、up(4)、tap(1)，一個不少、順序不變
        w, d, seq = self.sim(3, seconds=30, screen_on=1)
        self.assertEqual((w, seq), (2, "241241"))

    def test_screen_on_held_or_jittering_contact_still_wakes_one_round_without_phantom_pairs(self):
        w, d, seq = self.sim(0, screen_on=1)                              # 壓著 5 分鐘
        self.assertEqual((w, seq), (1, "2"))                              # 只有那一個 down
        for kind in (1, 4):
            w, d, seq = self.sim(kind, screen_on=1, delay=800)
            self.assertEqual(w, 1, kind)
            self.assertTrue(seq.startswith("2"), seq)
            self.assertLessEqual(self.replayed, 3, seq)                   # 待命中收下的只有叫醒的那一次接觸（down、up、tap），後面抖動的成對 down／up 不會被補進來

    def test_app_never_sees_up_move_or_tap_without_its_down(self):
        # 審查重現：螢幕亮、kind 1 delay 500 → "24141241…"，kind 4 delay 1300 → "2442"（待命中讀到的重按／抖動的 down 沒人收也沒被吃掉）
        for screen_on in (0, 1):
            for kind in range(5):
                for delay in (0, 200, 500, 800, 1300, 1900):
                    self.sim(kind, seconds=60, screen_on=screen_on, delay=delay)    # sim() 內建檢查孤兒事件
        w, d, seq = self.sim(1, seconds=60, screen_on=1, delay=500)
        self.assertEqual(w, 1)
        self.assertTrue(seq.startswith("241"), seq)

    def test_pure_function_edges(self):
        out = self.build_run("gcc", r"""
            #include <stdio.h>
            #include "touch_wake.h"
            int main(void) {
              ew_touch_wake s; ew_tw_init(&s);
              unsigned t = 4294966000u;                          /* 32 位元繞回也要對 */
              printf("%d", ew_tw_event(&s, 2, t));               /* 開機後第一下 down：新的按下 */
              t += 300; printf("%d", ew_tw_event(&s, 3, t));      /* move 忽略 */
              t += 300; printf("%d", ew_tw_event(&s, 4, t));      /* up 不叫醒 */
              t += 100; printf("%d", ew_tw_event(&s, 1, t));      /* up 之後的 tap 不是新的按下（也不重置安靜計時） */
              t += 400; printf("%d", ew_tw_event(&s, 2, t));      /* 放開才 500 ms：還沒就緒 */
              t += 300; printf("%d", ew_tw_event(&s, 4, t));
              t += 1000; printf("%d", ew_tw_event(&s, 2, t));     /* 放開後安靜 1 秒：新的按下 */
              t += 5000; printf("%d", ew_tw_event(&s, 2, t));     /* 沒有 up 的第二個 down（還壓著）：不是新的 */
              return 0;
            }
        """, FLAGS)
        self.assertEqual(out, "10000010")


class ReplayBuffer(CompiledCase):
    def run_seq(self, body):
        return self.build_run("gcc", r"""
            #include <stdio.h>
            #include "touch_replay.h"
            int main(void) {
              ew_touch_replay b; int k, x, y;
              ew_trb_clear(&b);
              %s
              while (ew_trb_pop(&b, &k, &x, &y)) printf("%%d:%%d,", k, x);
              return 0;
            }
        """ % body, FLAGS)

    def test_only_collects_after_begin_and_only_the_waking_contact(self):
        self.assertEqual(self.run_seq("ew_trb_feed(&b, 2, 1, 0);"), "")                         # 沒 begin（螢幕關著）：不收
        out = self.run_seq("ew_trb_begin(&b); ew_trb_feed(&b,2,1,0); ew_trb_feed(&b,3,2,0); ew_trb_feed(&b,4,3,0); ew_trb_feed(&b,1,1,0);"
                           "ew_trb_feed(&b,2,9,0); ew_trb_feed(&b,4,9,0);")
        self.assertEqual(out, "2:1,3:2,4:3,1:1,")                                              # 順序不變；tap 收進來；下一次接觸（9）不收
        out = self.run_seq("ew_trb_begin(&b); ew_trb_feed(&b,2,1,0); ew_trb_feed(&b,4,3,0); ew_trb_feed(&b,2,9,0); ew_trb_feed(&b,1,9,0);")
        self.assertEqual(out, "2:1,4:3,")                                                       # 沒有 tap（拖遠了）：up 後的 down 是新接觸，它的 tap 也不收

    def test_overflow_drops_the_oldest_moves_never_down_up_tap(self):
        out = self.run_seq("ew_trb_begin(&b); ew_trb_feed(&b,2,0,0);"
                           "for (int i = 1; i <= 40; ++i) ew_trb_feed(&b,3,i,0);"
                           "ew_trb_feed(&b,4,99,0); ew_trb_feed(&b,1,0,0);")
        items = out.rstrip(",").split(",")
        self.assertEqual(len(items), 16)
        self.assertEqual(items[0], "2:0")
        self.assertEqual(items[-2:], ["4:99", "1:0"])
        self.assertEqual(items[1], "3:28")                                                      # 最舊的 move 先丟，留下最新的 13 個（28..40）加 down、up、tap 共 16 個
        xs = [int(i.split(":")[1]) for i in items[1:-2]]
        self.assertEqual(xs, sorted(xs))


class BoardUsesIt(unittest.TestCase):
    src = "\n".join(l.split("//")[0] for l in (LCD / "main" / "app_main.cpp").read_text().splitlines())

    def test_standby_and_cycle_both_feed_the_same_tracker(self):
        body = self.src[self.src.index("int p_wired_wait"):self.src.index("int wake_reason")]
        self.assertIn("ew_tw_event(&g_tw", body)
        self.assertRegex(body, r"kind == 2 && fresh")
        self.assertIn("board::display_is_on()", body)                    # 吃掉與否看叫醒前螢幕亮不亮
        wake = body[body.index("kind == 2 && fresh"):]
        self.assertLess(wake.index("board::display_is_on()"), wake.index("board::display_on(board::ScreenWhy::Touch)"))   # 先看亮不亮，再點亮
        self.assertIn("ew_trb_begin(&g_trb)", body)
        self.assertIn("ew_trb_feed(&g_trb", body)
        self.assertRegex(body, r"else if \(kind == 2\) \{[^}]*board::touch_swallow_contact\(\)")   # 待命中讀到、不是叫醒的 down（重按、抖動）也整段吃掉
        poll = self.src[self.src.index("int p_touch"):]
        poll = poll[:poll.index("\n}\n")]
        self.assertIn("ew_tw_event(&g_tw", poll)

    def test_the_waking_contact_is_swallowed_but_its_up_still_reaches_the_tracker(self):
        body = self.src[self.src.index("int p_wired_wait"):self.src.index("int wake_reason")]
        self.assertIn("board::touch_swallow_contact()", body)          # 叫醒的那一下 down 之後，整段接觸吃掉
        poll = self.src[self.src.index("int p_touch"):]
        poll = poll[:poll.index("\n}\n")]
        self.assertRegex(poll, r"touch_poll\(kind, x, y, &swallowed\)")
        self.assertLess(poll.index("ew_tw_event(&g_tw"), poll.index("swallowed ? 0 : 1"))   # 先記進追蹤、再決定交不交給 app
        self.assertLess(poll.index("ew_trb_pop(&g_trb"), poll.index("board::touch_poll"))   # 先補收下的，再讀即時的
        self.assertNotIn("g_wake_touch", self.src)                     # 舊的「叫醒那一下 tap 交給這一輪」已拿掉（改由 touch_replay.h）

    def test_a_down_while_the_screen_is_off_inside_a_round_is_swallowed_too(self):
        """一輪進行中螢幕關著（閒置到時、app 叫它關）：第一下一樣只叫醒（R8）。和待命中的規則同一個函式（touch_swallow_contact）。"""
        poll = self.src[self.src.index("int p_touch"):]
        poll = poll[:poll.index("\n}\n")]
        gate = poll[poll.index("*kind == 2 && !board::display_is_on()"):]
        self.assertLess(gate.index("board::display_on(board::ScreenWhy::Touch)"), gate.index("board::touch_swallow_contact()"))
        self.assertLess(gate.index("board::touch_swallow_contact()"), gate.index("return 0;"))
        self.assertLess(poll.index("board::display_idle_check"), poll.index("ew_trb_pop"))   # 一輪進行中也顧閒置關屏


if __name__ == "__main__":
    unittest.main()
