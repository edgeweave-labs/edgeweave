"""權限檢查點。只有四類（contract 的 [permissions]），各自「自動／先問我」。

P1 全部「自動」，但每次 RPC 與每次訂閱都過這個檢查點，之後才有地方接「先問我」的介面。
"""
AUTO, ASK, DENY = "auto", "ask", "deny"


class Policy:
    def __init__(self, categories, modes=None):
        self.modes = {c: AUTO for c in categories}
        for k, v in (modes or {}).items():
            self.set(k, v)

    def set(self, category, mode):
        if category not in self.modes:
            raise KeyError("沒有這個權限類別：%s" % category)
        if mode not in (AUTO, ASK, DENY):
            raise ValueError("模式只能是 auto／ask／deny")
        self.modes[category] = mode

    def decide(self, category):
        """回傳 'allow' 或 'deny'（P1 沒有詢問介面，ask 視為尚未核准＝deny，原因另外標明）。"""
        mode = self.modes[category]
        return ("allow", mode) if mode == AUTO else ("deny", mode)
