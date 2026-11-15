"""trace.jsonl：每一次連線、宣告、綁定、發布、RPC、驗證結果。

一行一個 JSON 物件：{"n": 序號, "t": 秒（從 trace 建立起算）, "ev": 事件名, "node_id": 0x…, ...欄位}。
bytes 一律不原樣寫入（太大、不可讀），改寫成 {"bytes": 長度}；token 永遠不進 trace。
"""
import json
import time


def _clean(v):
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": len(v)}
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, float) and v != v:
        return "nan"
    return v


class Trace:
    def __init__(self, path=None, clock=time.monotonic, node_id=None):
        self.events = []
        self._f = open(path, "w", encoding="utf-8") if path else None
        self._clock = clock
        self._t0 = clock()
        self._n = 0
        self.node_id = node_id      # 沒指定 node_id 的事件算在這個節點（Hub）頭上

    def emit(self, ev, node_id=None, **fields):
        """node_id：這筆事件主要是哪個節點的事（整數）；不給就是 Hub 自己。寫成 0x… 十六進位字串。"""
        self._n += 1
        nid = node_id if node_id is not None else self.node_id
        rec = {"n": self._n, "t": round(self._clock() - self._t0, 3), "ev": ev,
               "node_id": ("0x%016x" % nid) if isinstance(nid, int) else nid}
        rec.update(_clean(fields))
        self.events.append(rec)
        if self._f:
            self._f.write(json.dumps(rec, ensure_ascii=False, sort_keys=False) + "\n")
            self._f.flush()
        return rec

    def find(self, ev, **match):
        return [e for e in self.events if e["ev"] == ev and all(e.get(k) == v for k, v in match.items())]

    def close(self):
        if self._f:
            self._f.close()
            self._f = None
