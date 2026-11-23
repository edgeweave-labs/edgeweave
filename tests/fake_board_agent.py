"""A fake model-research agent for tests: it plays a script of Claude Code stream-json events, writes the one output file and never
calls a model or the network. Documents it "reads" are local files under tests/data/boardgen/.

Used as the agent command by boardai.research (cfg["agent"]["argv"]). Environment: FAKE_SCRIPT = JSON {"calls": [[step...], [step...]]}
(the Nth call plays the Nth list; past the end it plays the last one); EW_BOARD_WORK and EW_BOARD_OUT come from the research code, like
for the real agent.
Steps:
  {"fetch": url, "doc": "acme-wiki.html"}   WebFetch tool use (the result is the local fixture)
  {"search": query}                         WebSearch tool use
  {"read": "uploads/x.pdf"}                 Read tool use of a file in the work folder
  {"write_out": text}                       write the output file (Write tool use)
  {"write_fixture": "name.toml"}            the same, text taken from tests/data/boardgen/<name>
  {"blocked": text}                         a tool call that the guard refused
  {"say": text} {"result": text} {"error": text} {"sleep": seconds}
"""
import json
import os
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data", "boardgen")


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
    work, target = os.environ["EW_BOARD_WORK"], os.environ["EW_BOARD_OUT"]
    script = json.load(open(os.environ["FAKE_SCRIPT"]))["calls"]
    counter = os.path.join(work, "fake-count")
    n = int(open(counter).read()) if os.path.exists(counter) else 0
    open(counter, "w").write(str(n + 1))
    with open(os.path.join(work, "fake-call-%d.json" % n), "w") as f:
        json.dump({"prompt": prompt, "argv": argv, "cwd": os.getcwd(), "env": {k: v for k, v in os.environ.items() if k.startswith("EW_")}}, f)
    steps = script[min(n, len(script) - 1)]
    out({"type": "system", "subtype": "init", "session_id": session, "cwd": work})
    final, err = "", None
    for i, st in enumerate(steps, 1):
        tid = "toolu_%d" % i

        def tool(name, inp, result="ok", is_error=False):
            out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}})
            out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": result, "is_error": is_error}]}})
        if "fetch" in st:
            doc = st.get("doc")
            tool("WebFetch", {"url": st["fetch"], "prompt": "read"}, open(os.path.join(DATA, doc), encoding="utf-8").read() if doc else "ok")
        elif "search" in st:
            tool("WebSearch", {"query": st["search"]})
        elif "read" in st:
            tool("Read", {"file_path": os.path.join(work, st["read"])})
        elif "write_out" in st or "write_fixture" in st:
            text = st["write_out"] if "write_out" in st else open(os.path.join(DATA, st["write_fixture"]), encoding="utf-8").read()
            os.makedirs(os.path.dirname(target), exist_ok=True)
            open(target, "w", encoding="utf-8").write(text)
            tool("Write", {"file_path": target, "content": text})
        elif "blocked" in st:
            tool("Bash", {"command": "ls"}, st["blocked"], True)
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
         "total_cost_usd": 0.05, "num_turns": len(steps), "usage": {"input_tokens": 10, "output_tokens": 20}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
