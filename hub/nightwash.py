"""夜間整頁洗白：每天一次，對「支援局部刷新」的螢幕送 `refresh = "full"`。

為什麼要洗：Spectra 6 的局部刷新只驅動一個視窗，連續做白色會逐次偏藍；節點自己用殘影債管（spec.ghost_hard、ghost_low），
但只靠債不夠——整天都在局部刷新的畫面（時鐘、儀表板）還是會慢慢偏。每天夜裡整頁刷新一次把它洗回來。

為什麼放在 Hub：所有 app 的 `display.scene.show` 都要經過 Hub 的 RPC 轉送，這裡是唯一一個「看得到時間、看得到每個節點宣告的 ghost_hard、
又不屬於任何一個 app」的地方。app 不必每個各寫一份（app 沙箱本來就沒有日期時間）；節點只認 show 的 `refresh` 參數，不認識時段。
規則：節點宣告 `ghost_hard > 0`（舊韌體只宣告 `partial_max` 時看 `partial_max > 0`，見 `declares_partial`）、這次 show 沒有指定 refresh（或 auto）、現在在時段內、這個節點今天還沒洗過 → 轉送時把 refresh 改成 full；
節點回覆成功才記為「今天洗過了」（失敗就留到下一次 show 再試）。節點醒著才收得到 show，所以「節點醒著時做一次」自然成立。
app 自己在時段內送 full 也算洗過。

時段預設 03:00–05:00（Hub 主機的本地時間）；環境變數 EDGEWEAVE_WASH_WINDOW 可換：「HH:MM-HH:MM」（起點要早於終點，不跨午夜），「off」＝關。
「今天洗過了」的記錄放在狀態目錄（正式場）或記憶體（開發用 Hub）。
"""
import json
import os
import re
import time
from pathlib import Path

DEFAULT_WINDOW = "03:00-05:00"
ENV = "EDGEWEAVE_WASH_WINDOW"


def declares_partial(spec):
    """這塊螢幕支援局部刷新、要不要夜間洗白：新韌體宣告 `ghost_hard`（有宣告就照它，0＝不支援）；
    只宣告已淘汰的 `partial_max` 的舊韌體（已出貨的 E1002 v0.1.3）照舊語意：`partial_max > 0`。兩種宣告都對應到同一個判斷。"""
    if spec.get("ghost_hard") is not None:
        return spec["ghost_hard"] > 0
    return (spec.get("partial_max") or 0) > 0


def parse_window(text):
    """「HH:MM-HH:MM」→ (起點分鐘, 終點分鐘)；「off」→ None。不合法就丟 ValueError（不默默改用預設）。"""
    t = (text or "").strip().lower()
    if t == "off":
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", t)
    if not m:
        raise ValueError("%s 要寫成 HH:MM-HH:MM（例如 %s）或 off，收到 %r" % (ENV, DEFAULT_WINDOW, text))
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    if h1 > 23 or h2 > 24 or m1 > 59 or m2 > 59 or (h2 == 24 and m2 != 0):
        raise ValueError("%s 的時間不合法：%r" % (ENV, text))
    a, b = h1 * 60 + m1, h2 * 60 + m2
    if a >= b:
        raise ValueError("%s 的起點要早於終點（不跨午夜）：%r" % (ENV, text))
    return a, b


class NightWash:
    def __init__(self, window=DEFAULT_WINDOW, wall=time.time, state_path=None):
        """window：「HH:MM-HH:MM」；wall：牆上時間（epoch 秒，測試換假的）；state_path：記錄哪個節點哪天洗過（None＝只放記憶體）。"""
        self.window = parse_window(window)
        self.wall = wall
        self.state_path = Path(state_path) if state_path else None
        self.last = {}                      # 節點名稱 → 洗過的日期 "YYYY-MM-DD"（本地）
        if self.state_path is not None and self.state_path.exists():
            try:
                self.last = dict(json.loads(self.state_path.read_text(encoding="utf-8")).get("last", {}))
            except (OSError, ValueError, AttributeError):
                self.last = {}              # 壞掉的記錄不能讓 Hub 起不來；最壞多洗一次

    @classmethod
    def from_env(cls, state_path=None, wall=time.time, env=None):
        return cls(window=(env if env is not None else os.environ).get(ENV, DEFAULT_WINDOW), wall=wall, state_path=state_path)

    def _now(self):
        t = time.localtime(self.wall())
        return time.strftime("%Y-%m-%d", t), t.tm_hour * 60 + t.tm_min

    def in_window(self):
        if self.window is None:
            return False
        _, minute = self._now()
        return self.window[0] <= minute < self.window[1]

    def due(self, node_name):
        """現在在時段內，而且這個節點今天還沒洗過。"""
        return self.in_window() and self.last.get(node_name) != self._now()[0]

    def done(self, node_name):
        self.last[node_name] = self._now()[0]
        if self.state_path is not None:
            tmp = self.state_path.with_suffix(".tmp")
            try:
                tmp.write_text(json.dumps({"v": 1, "last": self.last}, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.state_path)
            except OSError:
                pass                        # 記不起來最壞是多洗一次，不要讓 show 的回覆失敗
