"""sys.log 的環形緩衝（Python 版）：和 Molt 的 logring.c（deps/molt/src/logring.c）同一組規則，模擬節點用，
測試拿它和 C 版逐一比對（tests/test_logring.py）。規則的文字說明在 deps/molt/include/molt/logring.h。"""

MAX_LINE = 200


class LogRing:
    def __init__(self, cap=8192, epoch=1):
        if cap < 4 * (MAX_LINE + 1):
            raise ValueError("緩衝太小")
        self.cap = cap
        self.epoch = epoch or 1
        self.lines = []            # [(seq, bytes)] 完整行，最舊在前
        self.partial = bytearray()
        self.next_seq = 1
        self._esc = 0
        self._skipping = False

    @property
    def first_seq(self):
        return self.lines[0][0] if self.lines else self.next_seq

    def _used(self):
        return sum(len(t) + 1 for _, t in self.lines) + len(self.partial)

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        for c in data:
            self._byte(c)

    def _byte(self, c):
        if c == 0x0a:
            self._esc = 0                    # no sequence goes on over the end of a line: this one was cut off
        if self._esc == 1:
            self._esc = 2 if c == 0x5b else 0
            return
        if self._esc == 2:
            if 0x40 <= c <= 0x7e:
                self._esc = 0
            return
        if c == 0x1b:
            self._esc = 1
            return
        if c == 0x0a:
            self._skipping = False
            if not self.partial:
                return
            # 結尾換行也要佔空間：和 C 版一樣先騰出位置再收
            while self._used() + 1 > self.cap:
                if self.lines:
                    self.lines.pop(0)
                else:
                    break
            self.lines.append((self.next_seq, bytes(self.partial)))
            self.next_seq += 1
            self.partial = bytearray()
            return
        if c == 0x0d or (c < 0x20 and c != 0x09):
            return
        if c >= 0x7f:
            c = 0x3f
        if self._skipping:
            return
        if len(self.partial) >= MAX_LINE:
            self._skipping = True
            return
        while self._used() + 1 > self.cap:
            if self.lines:
                self.lines.pop(0)
            else:
                self.partial = bytearray()
                self._skipping = True
                return
        self.partial.append(c)

    def read(self, after=-1, max_lines=40, text_cap=2400, out_cap=40, epoch=0):
        """回 dict(lines=[(seq,text)], next, dropped, more, reset)。after<0＝取最後 max_lines 行。"""
        latest = self.next_seq - 1
        first = self.first_seq
        dropped = 0
        reset = False
        if after >= 0:
            start = after + 1
            if after > latest or (epoch and epoch != self.epoch):
                reset, start = True, first
            elif start < first:
                dropped, start = first - start, first
        elif self.lines and latest - first + 1 > max_lines:
            start = latest - max_lines + 1
        else:
            start = first
        nxt = after if (after >= 0 and after <= latest) else latest
        out, more, used = [], False, 0
        if self.lines and start <= latest:
            for seq, text in self.lines[start - first:]:
                if len(out) >= out_cap or len(out) >= max_lines or used + len(text) + 1 > text_cap:
                    more = True
                    break
                out.append((seq, text.decode("ascii")))
                used += len(text) + 1
                nxt = seq
        return {"lines": out, "epoch": self.epoch, "next": nxt, "dropped": dropped, "more": more, "reset": reset}
