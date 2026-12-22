"""trace.jsonl：每一次連線、宣告、綁定、發布、RPC、驗證結果。

一行一個 JSON 物件：{"n": 序號, "t": 秒（從 trace 建立起算）, "ev": 事件名, "node_id": 0x…, ...欄位}。
bytes 一律不原樣寫入（太大、不可讀），改寫成 {"bytes": 長度}；token 永遠不進 trace。
A text under a secret-looking name (password, api_token: hub/settingsdecl.py `looks_secret`) is written as [hidden].
"""
import json
import time

from hub.settingsdecl import looks_secret
from hub.storage import Storage

HIDDEN = "[hidden]"


def _clean(v):
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": len(v)}
    if isinstance(v, dict):
        return {str(k): HIDDEN if x and looks_secret(str(k), x) else _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, float) and v != v:
        return "nan"
    return v


class Trace:
    def __init__(self, path=None, clock=time.monotonic, node_id=None, max_events=None):
        self.events = []
        self.max_events = max_events      # 長時間執行時只留最近這麼多筆（檔案照寫）；None＝全留
        self.wall0 = time.time()          # trace 開始的牆上時間（epoch 秒）；事件的 t 加上它就是當時的時間
        self.listeners = []               # 每筆新事件呼叫一次（工作台的長輪詢靠它被叫醒）
        self._path = path
        self._files = Storage() if path else None      # its own thread: the trace goes on while a sync of another file takes long (hub/storage.py)
        if path:
            open(path, "w", encoding="utf-8").close()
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
        if self.max_events and len(self.events) > self.max_events + self.max_events // 4:
            del self.events[:len(self.events) - self.max_events]
        for cb in list(self.listeners):
            cb(rec)
        if self._files:
            self._files.append(self._path, json.dumps(rec, ensure_ascii=False, sort_keys=False) + "\n")
        return rec

    def now(self):
        """現在的 t（事件的 t 用同一個時鐘）。"""
        return round(self._clock() - self._t0, 3)

    def since(self, after, limit=500):
        """序號大於 after 的事件（最多 limit 筆）。序號是連續的，所以直接算位置。"""
        if not self.events:
            return []
        start = max(0, after + 1 - self.events[0]["n"])
        return self.events[start:start + limit]

    def find(self, ev, **match):
        return [e for e in self.events if e["ev"] == ev and all(e.get(k) == v for k, v in match.items())]

    def close(self):
        """Returns when every event is in the file."""
        if self._files:
            self._files.drain()
            self._files = None
