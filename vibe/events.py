"""agent 的串流輸出（Claude Code 的 stream-json）→ 少數幾種白話事件。

使用者看到的是一行一行的進度（「正在寫畫面」「電子紙拒絕了：第 3 個元素超出邊界」「完成」），不是終端機輸出。
原始輸出另外存檔，展開才看得到。這裡是純函式的狀態機：同樣的輸入產生同樣的事件。

事件：{"kind", "text", "lvl": ok|info|warn|error, "main": bool（False＝只在展開時顯示）, "detail": 原文或 None}
kind：start／write／design／sim／shot／press／ask／needs／read／blocked／fail／say／done
"""
import re

def _ev(kind, text, lvl="info", main=True, detail=None):
    return {"kind": kind, "text": text, "lvl": lvl, "main": main, "detail": detail}


def _short(p, app):
    p = str(p or "")
    marker = "/%s/" % app
    if marker in p:
        return p.split(marker, 1)[1]
    return p.rsplit("/", 1)[-1]


def _bash_args(cmd):
    from vibe.guard import Guard
    try:
        return Guard.split_command(cmd)
    except Exception:  # noqa: BLE001
        return str(cmd).split()


class Translator:
    def __init__(self, app, board_name=None):
        """board_name: model id -> the name people know it by (the engine passes the model library's); default: the id itself."""
        self.app = app
        self.board_name = board_name or str
        self.tools = {}            # tool_use id -> (name, input)

    def feed(self, msg):
        """吃一則串流訊息，回傳 0 到多個事件。"""
        t = msg.get("type")
        if t == "assistant":
            out = []
            for blk in (msg.get("message") or {}).get("content") or []:
                if blk.get("type") == "tool_use":
                    self.tools[blk["id"]] = (blk.get("name"), blk.get("input") or {})
                    e = self._tool_use(blk.get("name"), blk.get("input") or {})
                    if e:
                        out.append(e)
                elif blk.get("type") == "text" and (blk.get("text") or "").strip():
                    out.append(_ev("say", blk["text"].strip()[:400], main=False, detail=blk["text"]))
            return out
        if t == "user":
            out = []
            content = (msg.get("message") or {}).get("content")
            if isinstance(content, list):
                for blk in content:
                    if blk.get("type") == "tool_result":
                        out += self._tool_result(blk)
            return out
        return []

    # ------------------------------------------------------------------ 工具呼叫

    def _tool_use(self, name, inp):
        app = self.app
        if name in ("Write", "Edit", "MultiEdit"):
            f = _short(inp.get("file_path"), app)
            if f == "main.lua":
                return _ev("write", "正在寫畫面的程式（main.lua）", detail=f)
            if f == "app.toml":
                return _ev("write", "設定這個小專案要用哪些能力、說明與更新頻率（app.toml）", detail=f)
            if f.startswith("design/"):
                return _ev("design", "寫設計稿（%s）" % f, detail=f)
            return _ev("write", "寫 %s" % f, main=f in ("SPEC.md",), detail=f)
        if name == "Read":
            f = str(inp.get("file_path") or "")
            if f.endswith(".png"):
                return _ev("read", "看畫面圖（%s）" % f.rsplit("/", 1)[-1], detail=f)
            return _ev("read", "讀 %s" % f.rsplit("/", 1)[-1], main=False, detail=f)
        if name in ("Glob", "Grep"):
            return _ev("read", "找檔案", main=False, detail=str(inp))
        if name == "Bash":
            return self._bash(inp.get("command"))
        return _ev("info", "用了 %s" % name, main=False, detail=str(inp)[:300])

    def _bash(self, cmd):
        a = _bash_args(cmd)
        sub = [x for x in a[1:] if x != "--json"]
        s0 = sub[0] if sub else ""
        if s0 == "mock":
            board = sub[1] if len(sub) > 1 else ""
            return _ev("design", "畫設計圖（%s）" % self.board_name(board), detail=cmd)
        if s0 == "shot":
            return _ev("shot", "從 %s 讀回畫面" % (sub[1] if len(sub) > 1 else "節點"), detail=cmd)
        if s0 == "press":
            return _ev("press", "在模擬板子上按 %s" % (" ".join(sub[1:3])), detail=cmd)
        if s0 == "set":
            return _ev("press", "對模擬節點注入數值（%s）" % " ".join(sub[1:4]), detail=cmd)
        if s0 in ("pool", "doctor"):
            return _ev("info", "看有哪些能力可以用" if s0 == "pool" else "檢查環境", main=False, detail=cmd)
        if s0 == "vibe":
            v = sub[1] if len(sub) > 1 else ""
            if v == "check":
                return _ev("sim", "在模擬場跑一次，並從每個螢幕讀回畫面", detail=cmd)
            if v == "designs":
                return _ev("ask", "交出設計稿，等你選", detail=cmd)
            if v == "choice":
                return _ev("ask", "問你一個問題：" + (sub[2] if len(sub) > 2 else ""), detail=cmd)
            if v == "needs":
                return _ev("needs", "這需要平台先支援：" + (sub[2] if len(sub) > 2 else ""), lvl="warn", detail=cmd)
            return _ev("info", "設定顯示名稱", main=False, detail=cmd)
        return _ev("info", "執行指令", main=False, detail=cmd)

    # ------------------------------------------------------------------ 工具結果

    def _tool_result(self, blk):
        name, inp = self.tools.get(blk.get("tool_use_id"), (None, {}))
        text = blk.get("content")
        if isinstance(text, list):
            text = "\n".join(b.get("text", "") for b in text if isinstance(b, dict))
        text = str(text or "")
        out = []
        if blk.get("is_error"):
            low = text.lower()
            if "vibe 權限" in text or "permission" in low or "denied" in low or "not allowed" in low or "權限" in text:
                first = text.strip().splitlines()[0][:200] if text.strip() else "被擋下"
                first = re.sub(r"^(PreToolUse:\w+ hook error: )?(vibe 權限：)?", "", first)      # 去掉 Claude Code 和 hook 加的前綴，留人話
                out.append(_ev("blocked", "被擋下（權限只開給這個小專案）：" + first, lvl="warn", detail=text[:800]))
            else:
                out.append(_ev("fail", "指令失敗：" + (text.strip().splitlines()[0][:140] if text.strip() else ""), lvl="warn",
                               main=False, detail=text[:800]))
            return out
        if name == "Bash":
            cmd = inp.get("command")
            a = [x for x in _bash_args(cmd)[1:] if x != "--json"]
            if a[:2] == ["vibe", "check"]:
                for line in text.splitlines():
                    s = line.strip()
                    if s.startswith("問題 "):
                        out.append(_ev("sim", s[3:].strip(), lvl="error", detail=text[:1500]))
                if "結論：通過" in text:
                    out.append(_ev("sim", "模擬場讀回的畫面沒有問題", lvl="ok", detail=text[:1500]))
                elif "結論：沒通過" in text and not out:
                    out.append(_ev("sim", "模擬場驗證沒通過", lvl="error", detail=text[:1500]))
            elif a[:1] == ["mock"] and "場景被拒絕" in text:
                out.append(_ev("design", re.sub(r"^.*場景被拒絕：", "設計稿被規格擋下：", text.strip().splitlines()[0]), lvl="warn", detail=text[:800]))
            elif a[:1] == ["mock"]:
                out.append(_ev("design", "設計圖畫好了", lvl="ok", main=False, detail=text[:400]))
        return out


def finish_event(res):
    """一次 agent 呼叫結束的事件（成本、耗時）。"""
    if res.ok:
        return _ev("done", "agent 做完了（%.0f 秒）" % res.seconds, lvl="ok", main=False,
                   detail="%d 個回合，費用 %s" % (res.turns, ("US$%.4f" % res.cost_usd) if res.cost_usd is not None else "沒有回報"))
    return _ev("fail", "agent 沒有做完：%s" % (res.error or "原因不明"), lvl="error", detail=res.raw_error)
