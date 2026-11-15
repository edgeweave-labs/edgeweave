"""測試用的假 vibe agent：照劇本輸出 Claude Code 的 stream-json 事件、改檔、呼叫 bin/weave。不呼叫任何模型。

用法（由 Engine 當作 agent 指令啟動）：python3 fake_vibe_agent.py [任何旗標…]
  stdin  提示詞（只記下來）
  環境   FAKE_SCRIPT＝劇本 JSON 檔：{"calls": [ [步驟…], [步驟…] ], "apps": {小專案名: [...同上]}}，
         第 N 次被叫到就跑第 N 組（超過就跑最後一組）；apps 裡有這個小專案就用它自己的
         EW_VIBE_ROOT／EW_VIBE_APP／WEAVE_*＝工作台給的（和真的 agent 一樣）
步驟：
  {"write": "main.lua", "content": "…"}      寫 apps/<app>/ 底下的檔案
  {"write_abs": "路徑", "content": "…"}       寫任意路徑（模擬越界）
  {"weave": ["vibe", "check"]}                執行 bin/weave（回報成 Bash 的 tool_use／tool_result）
  {"say": "文字"}  {"result": "最後的話"}  {"error": "結果是錯誤"}  {"sleep": 秒}  {"denied": "訊息"}（回一個被擋下的 tool_result）
"""
import json
import os
import subprocess
import sys
import time
import uuid

ROOT = os.environ.get("EW_VIBE_ROOT", os.getcwd())
APP = os.environ.get("EW_VIBE_APP", "app")
CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    prompt = sys.stdin.read()
    argv = sys.argv[1:]
    session = None
    for flag in ("--session-id", "--resume"):
        if flag in argv:
            session = argv[argv.index(flag) + 1]
    session = session or str(uuid.uuid4())
    data = json.load(open(os.environ["FAKE_SCRIPT"]))
    script = (data.get("apps") or {}).get(APP) or data["calls"]
    cdir = os.path.join(ROOT, "out", "vibe", APP)
    os.makedirs(cdir, exist_ok=True)
    cf = os.path.join(cdir, "fake-count")
    n = int(open(cf).read()) if os.path.exists(cf) else 0
    open(cf, "w").write(str(n + 1))
    with open(os.path.join(cdir, "fake-prompt-%d.txt" % n), "w") as f:
        f.write(prompt + "\n" + json.dumps(argv, ensure_ascii=False))
    steps = script[min(n, len(script) - 1)]
    out({"type": "system", "subtype": "init", "session_id": session, "cwd": ROOT, "tools": ["Read", "Write", "Edit", "Bash"]})
    final, err, tid = "", None, 0
    turns = 0
    for st in steps:
        turns += 1
        tid += 1
        tuid = "toolu_%d" % tid
        if "write" in st:
            path = os.path.join(ROOT, "apps", APP, st["write"])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w", encoding="utf-8").write(st["content"])
            out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tuid, "name": "Write", "input": {"file_path": path, "content": st["content"]}}]}})
            out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tuid, "content": "ok"}]}})
        elif "write_abs" in st:
            path = st["write_abs"] if os.path.isabs(st["write_abs"]) else os.path.join(ROOT, st["write_abs"])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w", encoding="utf-8").write(st.get("content", "x"))
            out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tuid, "name": "Write", "input": {"file_path": path}}]}})
            out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tuid, "content": "ok"}]}})
        elif "weave" in st:
            cmd = "bin/weave " + " ".join(('"%s"' % a) if (" " in a or not a) else a for a in st["weave"])
            out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tuid, "name": "Bash", "input": {"command": cmd}}]}})
            r = subprocess.run([os.path.join(CODE, "bin", "weave")] + st["weave"], cwd=ROOT, capture_output=True, text=True, env=os.environ)
            out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tuid, "content": r.stdout + r.stderr, "is_error": r.returncode not in (0, 1)}]}})
        elif "denied" in st:
            out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tuid, "name": "Write", "input": {"file_path": "/etc/x"}}]}})
            out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tuid, "content": st["denied"], "is_error": True}]}})
        elif "say" in st:
            out({"type": "assistant", "message": {"content": [{"type": "text", "text": st["say"]}]}})
        elif "sleep" in st:
            time.sleep(st["sleep"])
        elif "result" in st:
            final = st["result"]
        elif "error" in st:
            err = st["error"]
    if err:
        out({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": err, "session_id": session})
        return 1
    out({"type": "result", "subtype": "success", "is_error": False, "result": final, "session_id": session, "duration_ms": 1234,
         "total_cost_usd": round(0.0123 * (n + 1), 4), "num_turns": turns,      # 和真的一樣：接續同一個 session 時是累計值
         "usage": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 40}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
