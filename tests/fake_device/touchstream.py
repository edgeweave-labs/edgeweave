"""觸控事件流的 Python 版：和 firmware/idf/lcd349/components/lcd_board/include/touch_stream.h（內含 touch_debounce.h）同一份規則。

節點的 drag(points, interval_ms) 用它產生和真機一樣的 down、move（節流）、up、tap 序列。
兩邊的規則是兩份實作，tests/test_touch_stream.py 對同一串輸入逐筆比對 C 和這裡的輸出，改一邊就會失敗。
"""
MASK = 0xFFFFFFFF

UP_AFTER_MS = 120
TAP_MIN_GAP_MS = 250
MOVE_MIN_MS = 50
MOVE_MIN_PX = 4
TAP_MAX_PX = 8
TAP_MAX_MS = 400

TAP, DOWN, MOVE, UP = 1, 2, 3, 4
NAMES = {TAP: "tap", DOWN: "down", MOVE: "move", UP: "up"}


def _d2(ax, ay, bx, by):
    return (ax - bx) ** 2 + (ay - by) ** 2


class _Debounce:
    """touch_debounce.h 的 ew_td_step：回 'down'（按下邊緣）、'up'（放開）或 None。"""

    def __init__(self):
        self.down = self.absent = self.have_tap = self.muted = False
        self.absent_since = self.last_tap = 0

    def step(self, contact, now):
        if contact:
            self.absent = False
            if self.down:
                return None
            self.down = True
            if self.have_tap and ((now - self.last_tap) & MASK) < TAP_MIN_GAP_MS:
                self.muted = True
                return None
            self.muted = False
            self.have_tap = True
            self.last_tap = now
            return "down"
        if not self.down:
            return None
        if not self.absent:
            self.absent = True
            self.absent_since = now
            return None
        if ((now - self.absent_since) & MASK) >= UP_AFTER_MS:
            self.down = self.absent = False
            if self.muted:
                self.muted = False
                return None
            return "up"
        return None


class TouchStream:
    def __init__(self):
        self.deb = _Debounce()
        self.active = self.swallow = False
        self.x = self.y = self.down_x = self.down_y = 0
        self.down_ms = self.last_contact_ms = self.sent_ms = 0
        self.sent_x = self.sent_y = 0
        self.max_d2 = 0
        self.tap = None

    def swallow_contact(self):
        """ew_ts_swallow of touch_stream.h: the contact in progress goes to nobody; no move and no tap follow, and its up says it was swallowed."""
        if self.active:
            self.swallow = True

    def poll(self, contact, x, y, now):
        """回 (kind, x, y, swallowed) 或 None（一次 poll 最多一個事件；up 之後的 tap 在下一次 poll 回）。"""
        now &= MASK
        if self.tap is not None:
            x, y = self.tap
            self.tap = None
            return (TAP, x, y, False)
        if contact:
            self.x, self.y = x, y
        ev = self.deb.step(contact, now)
        if ev == "down":
            self.active, self.swallow = True, False
            self.down_x = self.sent_x = x
            self.down_y = self.sent_y = y
            self.down_ms = self.sent_ms = self.last_contact_ms = now
            self.max_d2 = 0
            return (DOWN, x, y, False)
        if ev == "up":
            if not self.active:
                return None
            self.active = False
            if self.swallow:
                self.swallow = False
                return (UP, self.x, self.y, True)
            if self.max_d2 < TAP_MAX_PX ** 2 and ((self.last_contact_ms - self.down_ms) & MASK) < TAP_MAX_MS:
                self.tap = (self.down_x, self.down_y)
            return (UP, self.x, self.y, False)
        if contact and self.active:
            self.last_contact_ms = now
            self.max_d2 = max(self.max_d2, _d2(x, y, self.down_x, self.down_y))
            if (not self.swallow and ((now - self.sent_ms) & MASK) >= MOVE_MIN_MS
                    and _d2(x, y, self.sent_x, self.sent_y) >= MOVE_MIN_PX ** 2):
                self.sent_x, self.sent_y, self.sent_ms = x, y, now
                return (MOVE, x, y, False)
        return None


def drag_events(points, interval_ms, start_ms=0):
    """一次接觸：points 是 [(x, y), ...]，每 interval_ms 一點，之後放開。回傳 [{"kind", "x", "y"}, ...]（和真機同序）。"""
    s = TouchStream()
    out = []
    t = start_ms
    step = max(1, min(interval_ms, 20))   # 放開之後用真機的輪詢間隔（約 20 ms）等去彈跳

    def feed(contact, x, y, now):
        r = s.poll(contact, x, y, now)
        while r is not None:
            out.append({"kind": NAMES[r[0]], "x": r[1], "y": r[2]})
            r = s.poll(contact, x, y, now) if s.tap is not None else None

    for x, y in points:
        feed(True, x, y, t)
        t += interval_ms
    for _ in range(40):    # 放開後最多等 40 輪（去彈跳要 120 ms 沒接觸）
        feed(False, 0, 0, t)
        t += step
        if not s.active and s.tap is None:
            break
    return out
