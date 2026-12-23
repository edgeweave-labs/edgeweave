"""trace.jsonl：每一次連線、宣告、綁定、發布、RPC、驗證結果。

一行一個 JSON 物件：{"n": 序號, "t": 秒（從 trace 建立起算）, "ev": 事件名, "node_id": 0x…, ...欄位}。
bytes 一律不原樣寫入（太大、不可讀），改寫成 {"bytes": 長度}；token 永遠不進 trace。
A text under a secret-looking name (password, api_token: hub/settingsdecl.py `looks_secret`) is written as [hidden].
What an event holds comes from devices, apps and callers, so it has a limit: a text longer than TEXT_MAX is cut and says how much is gone; of a field longer than
FIELD_MAX (as JSON) a list keeps its beginning and a map only says how long it was ({"omitted": length}).
"""
import json
import math
import time

from hub import private
from hub.settingsdecl import looks_secret
from hub.storage import Storage

HIDDEN = "[hidden]"
TEXT_MAX = 4000
FIELD_MAX = 64 * 1024


def _cut(s):
    return s if len(s) <= TEXT_MAX else "%s… (+%d)" % (s[:TEXT_MAX], len(s) - TEXT_MAX)


def _field(v):
    """One field of an event as it is kept: cleaned, and not longer than FIELD_MAX."""
    v = _clean(v)
    if not isinstance(v, (dict, list)):
        return v
    size = len(json.dumps(v, ensure_ascii=False))
    if size <= FIELD_MAX:
        return v
    if isinstance(v, dict):
        return {"omitted": size}
    out, room = [], FIELD_MAX - 2
    for x in v:
        room -= len(json.dumps(x, ensure_ascii=False)) + 2
        if room < 0:
            break
        out.append(x)
    return out


def _clean(v):
    if isinstance(v, str):
        return _cut(v)
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": len(v)}
    if isinstance(v, dict):
        return {_cut(str(k)): HIDDEN if x and looks_secret(str(k), x) else _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return str(v)                     # "nan", "inf", "-inf": JSON has no number for them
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
            private.open_file(path).close()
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
        rec.update((k, HIDDEN if v and looks_secret(k, v) else _field(v)) for k, v in fields.items())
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

    def waiting(self):
        """The events that are not in the file yet: hub/storage.py `Storage.waiting`."""
        files = self._files
        return files.waiting() if files else None

    def close(self):
        """Returns when every event is in the file."""
        if self._files:
            self._files.drain()
            self._files = None
