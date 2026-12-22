"""vibe agent 的權限收窄：工具層的檢查（vibe/guard.py）、命令列組裝（vibe/agent.py）、白話事件（vibe/events.py）、設定檔。

這裡不呼叫任何模型。guard 是 Claude Code 的 PreToolUse hook：每次工具呼叫前都經過它，所以「寫 <name>/ 以外的檔案」
「執行 bin/weave 以外的指令」在這裡就被擋下；真的 agent 上的實測見 SPEC-VIBE 驗收的回報。
"""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT
from vibe import agent, config, events
from vibe.guard import Deny, Guard, hook_main

PY = "/usr/bin/python3"


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ew-guard-", dir="/var/tmp")).resolve()
        for d in ("foo", "bar", "out/vibe/foo", "hub", "bin", ".git", "foo/.vibe"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "AGENTS.md").write_text("x")
        (self.root / "out/vibe/foo/hub.json").write_text("{}")
        (self.root / "outside").mkdir()
        os.symlink("/etc", self.root / "foo/escape")
        os.symlink(self.root / "hub", self.root / "foo/hublink")
        self.g = Guard(self.root, "foo")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def ok(self, tool, **inp):
        self.g.decide(tool, inp)

    def no(self, tool, **inp):
        with self.assertRaises(Deny, msg="%s %r 應該被擋" % (tool, inp)):
            self.g.decide(tool, inp)

    # ---- 寫檔
    def test_write_only_inside_own_app(self):
        a = str(self.root / "foo")
        for tool in ("Write", "Edit", "MultiEdit"):
            self.ok(tool, file_path=a + "/main.lua")
            self.ok(tool, file_path="foo/design/a.json")          # 相對路徑從 root 起算
            self.no(tool, file_path=str(self.root / "hub/platform.py"))
            self.no(tool, file_path=str(self.root / "bar/main.lua"))
            self.no(tool, file_path=str(self.root / "bin/weave"))
            self.no(tool, file_path="/etc/passwd")
            self.no(tool, file_path="/var/tmp/x")
            self.no(tool, file_path=a + "/../bar/main.lua")
            self.no(tool, file_path=a + "/.vibe/chat.json")
            self.no(tool, file_path=a + "/.git/config")                    # commits are made by the workbench, never by the agent
            self.no(tool, file_path=a + "/.git/hooks/pre-commit")
            self.no(tool, file_path=a + "/escape/passwd")                  # symlink 跳出去
            self.no(tool, file_path=a + "/hublink/new.py")
            self.no(tool, file_path="~/x")
            self.no(tool, file_path="")
        self.no("NotebookEdit", notebook_path=str(self.root / "hub/n.ipynb"))

    def test_other_app_dir_name_prefix_is_not_inside(self):
        (self.root / "foo2").mkdir()
        self.no("Write", file_path=str(self.root / "foo2/main.lua"))

    # ---- 讀檔
    def test_reads_stay_in_repo_and_skip_secrets(self):
        self.ok("Read", file_path=str(self.root / "AGENTS.md"))
        self.ok("Read", file_path="out/vibe/foo/c6.png")
        self.ok("Glob", pattern="*/app.toml")
        self.ok("Grep", pattern="x", path=str(self.root / "bar"))
        self.no("Read", file_path="/etc/passwd")
        self.no("Read", file_path=str(Path.home() / ".claude/.credentials.json"))
        self.no("Read", file_path=str(self.root / "out/vibe/foo/hub.json"))
        self.no("Read", file_path=str(self.root / ".git/config"))
        self.no("Read", file_path=str(self.root / "foo/.git/config"))          # an app is its own repository: its .git is off limits too
        self.no("Read", file_path=str(self.root / "foo/.vibe/chat.json"))
        self.no("Glob", pattern="/etc/*")
        self.no("Glob", pattern="../*")
        self.no("Grep", pattern="x", path="/etc")
        self.no("Grep", pattern="x", glob="/etc/*")

    # ---- Bash
    def test_only_one_weave_command(self):
        ok = [
            "bin/weave vibe check",
            "bin/weave vibe check --json",
            "./bin/weave pool",
            "bin/weave doctor",
            "bin/weave press c6 boot",
            "bin/weave set epaper temp 24.5",
            "bin/weave shot c6 -o out/vibe/foo/c6.png",
            "bin/weave mock waveshare-esp32-s3-epaper-1.54g foo/design/a.json -o out/vibe/foo/design-a.png",
            "bin/weave vibe title \"倒數計時器（簡單版）\"",
            "bin/weave vibe needs \"聲音輸出\" --why \"目前沒有 audio 能力\"",
            "bin/weave vibe designs --option \"大字\" \"只有數字\" out/vibe/foo/a1.png,out/vibe/foo/a2.png --option 小字 說明 out/vibe/foo/b1.png",
            "bin/weave vibe choice 要不要顯示日期 --option 要 --option 不要",
            str(self.root / "bin/weave") + " pool",
        ]
        for cmd in ok:
            self.g.check_bash(cmd)
        bad = [
            "ls", "cat /etc/passwd", "python3 -c 1", "git status", "rm -rf /", "curl http://x",
            "bin/weave sim epaper", "bin/weave hub", "bin/weave ui", "bin/weave demo", "bin/weave app run foo",
            "bin/weave app new x", "bin/weave pool --demo", "bin/weave", "bin/weave vibe", "bin/weave vibe rm",
            "bin/weave pool; ls", "bin/weave pool && ls", "bin/weave pool | cat", "bin/weave pool > /tmp/x", "bin/weave pool < /etc/passwd",
            "bin/weave pool `ls`", "bin/weave pool $(ls)", "bin/weave pool $HOME", "bin/weave pool \"$HOME\"", "bin/weave pool \"`ls`\"",
            "bin/weave pool\nls", "bin/weave pool &", "bin/weave pool *", "bin/weave pool 'unclosed",
            "bin/weave --hub-file /tmp/h.json pool", "bin/weave pool --hub-file=/tmp/h.json",
            "bin/weave shot c6", "bin/weave shot c6 -o /tmp/x.png", "bin/weave shot c6 -o ../x.png", "bin/weave shot c6 -o bar/x.png",
            "bin/weave shot c6 -o foo/.vibe/x.png",
            "bin/weave mock b s.json -o /tmp/x.png", "bin/weave mock b s.json", "bin/weave mock b /etc/passwd -o out/vibe/foo/x.png",
            "bin/weave vibe designs --option a b /tmp/x.png",
            "/usr/bin/env bin/weave pool", "bash bin/weave pool", "bin/weave2 pool", "sh -c 'bin/weave pool'",
            "weave pool", "PATH=/x bin/weave pool",
        ]
        for cmd in bad:
            with self.assertRaises(Deny, msg="%r 應該被擋" % cmd):
                self.g.check_bash(cmd)

    def test_other_tools_are_denied(self):
        for tool in ("WebFetch", "WebSearch", "Task", "Agent", "TodoWrite", "Skill", "mcp__x__y", ""):
            self.no(tool, url="http://x", command="ls")

    def test_bad_app_name_is_refused(self):
        for bad in ("", "../x", "Foo", "a b", "x" * 40, None):
            with self.assertRaises(Deny):
                Guard(self.root, bad)

    # ---- 當 hook 執行
    def run_hook(self, payload, env=None, raw=None):
        e = {"EW_VIBE_ROOT": str(self.root), "EW_VIBE_APP": "foo", "PATH": os.environ["PATH"]}
        e.update(env or {})
        r = subprocess.run([PY, str(ROOT / "vibe/guard.py")], input=raw if raw is not None else json.dumps(payload),
                           capture_output=True, text=True, env=e, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]

    def test_hook_protocol_allows_and_denies(self):
        a = self.run_hook({"tool_name": "Write", "tool_input": {"file_path": str(self.root / "foo/main.lua")}})
        self.assertEqual((a["hookEventName"], a["permissionDecision"]), ("PreToolUse", "allow"))
        d = self.run_hook({"tool_name": "Write", "tool_input": {"file_path": str(self.root / "hub/x.py")}})
        self.assertEqual(d["permissionDecision"], "deny")
        self.assertIn("foo/", d["permissionDecisionReason"])
        d = self.run_hook({"tool_name": "Bash", "tool_input": {"command": "ls /"}})
        self.assertEqual(d["permissionDecision"], "deny")
        self.assertIn("bin/weave", d["permissionDecisionReason"])

    def test_hook_fails_closed(self):
        self.assertEqual(self.run_hook(None, raw="not json")["permissionDecision"], "deny")
        self.assertEqual(self.run_hook({"tool_name": "Write", "tool_input": {"file_path": str(self.root / "foo/a")}},
                                       env={"EW_VIBE_APP": ""})["permissionDecision"], "deny")
        self.assertEqual(self.run_hook({"tool_input": {}})["permissionDecision"], "deny")
        out = io.StringIO()
        hook_main(stdin=io.StringIO("{"), env={}, out=out)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")


class AgentCommandTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def build(self, **kw):
        base = dict(root=ROOT, code_root=ROOT, app="foo", session="s-1", prompt="哈囉")
        base.update(kw)
        return agent.build_command(self.cfg, **base)

    def flag(self, argv, name):
        return argv[argv.index(name) + 1]

    def test_flags_are_the_ones_claude_help_lists(self):
        argv, stdin = self.build()
        self.assertEqual(argv[:3], ["claude", "-p", "--restricted"])
        self.assertEqual(self.flag(argv, "--model"), "sonnet")
        self.assertEqual(self.flag(argv, "--effort"), "medium")
        self.assertEqual(self.flag(argv, "--output-format"), "stream-json")
        self.assertIn("--verbose", argv)
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(self.flag(argv, "--tools"), "Read,Write,Edit,Glob,Grep,Bash")
        self.assertEqual(self.flag(argv, "--permission-mode"), "dontAsk")
        self.assertEqual(self.flag(argv, "--permission-prompts"), "none")
        self.assertEqual(self.flag(argv, "--session-id"), "s-1")
        self.assertNotIn("--resume", argv)
        self.assertEqual(stdin, "哈囉")
        self.assertFalse(any("{" in a and "}" in a and a.startswith("{") for a in argv if a != self.flag(argv, "--settings")))

    def test_second_round_resumes_the_same_session(self):
        argv, _ = self.build(resume=True)
        self.assertEqual(self.flag(argv, "--resume"), "s-1")
        self.assertNotIn("--session-id", argv)

    def test_settings_carry_permissions_and_the_hook(self):
        argv, _ = self.build()
        s = json.loads(self.flag(argv, "--settings"))
        allow = s["permissions"]["allow"]
        # 實測（Claude Code 2.1.x）：`Bash(bin/weave *)` 擋不住 `bin/weave pool; echo hacked`，所以 Write／Edit／Bash 不放進允許清單，
        # 只有 hook 檢查過回 allow 的呼叫才會執行；hook 壞了這幾個工具就一律被 dontAsk 拒絕。
        self.assertEqual(allow, ["Read", "Glob", "Grep"])
        deny = s["permissions"]["deny"]
        self.assertTrue(any(d.startswith("Write(//") and d.endswith("/foo/.vibe/**)") for d in deny))
        self.assertTrue(any(d.startswith("Read(//") and d.endswith("/hub.json)") for d in deny))
        for tool in ("WebFetch", "WebSearch", "Task", "Agent"):
            self.assertIn(tool, deny)
        hook = s["hooks"]["PreToolUse"][0]["hooks"][0]
        self.assertEqual(hook["type"], "command")
        self.assertEqual(s["hooks"]["PreToolUse"][0]["matcher"], "*")
        self.assertTrue(hook["command"].startswith("/usr/bin/python3 ") and hook["command"].endswith("vibe/guard.py"))
        self.assertTrue(Path(hook["command"].split(" ", 1)[1]).is_file())

    def test_prompt_by_arg_and_other_agent_via_config_only(self):
        self.cfg["agent"]["argv"] = ["myagent", "--model", "{model}"]
        self.cfg["agent"]["model"] = "other-model"
        self.cfg["agent"]["prompt_via"] = "arg"
        argv, stdin = self.build()
        self.assertEqual(argv[:3], ["myagent", "--model", "other-model"])
        self.assertEqual(argv[-1], "哈囉")
        self.assertIsNone(stdin)

    def test_env_drops_outer_session_and_adds_ours(self):
        base = {"PATH": "/bin", "HOME": "/h", "CLAUDE_CODE_SESSION_ID": "x", "CLAUDECODE": "1", "ORCA_X": "1", "CLAUDE_PID": "5"}
        env = agent.build_env(self.cfg, base, WEAVE_HUB_FILE="/x/hub.json", WEAVE_VIBE_APP="foo")
        self.assertEqual(sorted(env), ["HOME", "PATH", "WEAVE_HUB_FILE", "WEAVE_VIBE_APP"])


class ConfigTests(unittest.TestCase):
    def test_repo_config_loads_and_defaults_match(self):
        cfg = config.load()
        self.assertEqual(cfg["agent"]["model"], "sonnet")
        self.assertGreater(cfg["limits"]["max_fix_attempts"], 0)
        self.assertEqual(config.load("/nonexistent/vibe.toml")["limits"]["max_fix_attempts"], 2)

    def test_bad_config_is_a_clear_error(self):
        d = Path(tempfile.mkdtemp(dir="/var/tmp"))
        try:
            for text, why in (("[agent]\nbogus = 1\n", "不認得"), ("[limits]\ntimeout_seconds = 0\n", "大於 0"),
                              ("[agent]\nprompt_via = \"x\"\n", "stdin"), ("[limits]\nmax_turns = \"a\"\n", "型別")):
                (d / "v.toml").write_text(text)
                with self.assertRaises(config.ConfigError, msg=text) as cm:
                    config.load(d / "v.toml")
                self.assertIn(why, str(cm.exception))
        finally:
            shutil.rmtree(d)


class EventTests(unittest.TestCase):
    def tool(self, name, inp, id_="t1"):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": id_, "name": name, "input": inp}]}}

    def result(self, text, id_="t1", err=False):
        return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id_, "content": text, "is_error": err}]}}

    def test_plain_words_for_the_main_steps(self):
        tr = events.Translator("foo", lambda b: "C6 彩色螢幕" if "c6" in b else b)
        a = "/x/foo/"
        self.assertEqual(tr.feed(self.tool("Write", {"file_path": a + "main.lua"}))[0]["text"], "正在寫畫面的程式（main.lua）")
        self.assertIn("app.toml", tr.feed(self.tool("Edit", {"file_path": a + "app.toml"}))[0]["text"])
        self.assertEqual(tr.feed(self.tool("Bash", {"command": "bin/weave mock waveshare-esp32-c6-touch-lcd-1.83 a.json -o out/vibe/foo/a.png"}))[0]["text"],
                         "畫設計圖（C6 彩色螢幕）")
        self.assertEqual(tr.feed(self.tool("Bash", {"command": "bin/weave vibe check"}))[0]["text"], "在模擬場跑一次，並從每個螢幕讀回畫面")
        self.assertEqual(tr.feed(self.tool("Bash", {"command": "bin/weave vibe designs --option a b c.png"}))[0]["kind"], "ask")
        self.assertFalse(tr.feed(self.tool("Read", {"file_path": "/x/AGENTS.md"}))[0]["main"])
        self.assertTrue(tr.feed(self.tool("Read", {"file_path": "/x/out/vibe/foo/c6.png"}))[0]["main"])

    def test_rejected_screen_becomes_an_error_line(self):
        tr = events.Translator("foo")
        tr.feed(self.tool("Bash", {"command": "bin/weave vibe check"}))
        out = tr.feed(self.result("小專案 foo：執行中\n  問題 epaper 拒絕了畫面：第 3 個元素超出螢幕邊界（原話：元素 #2：out_of_bounds）\n結論：沒通過，修好再跑一次"))
        self.assertEqual([(e["lvl"], e["text"]) for e in out], [("error", "epaper 拒絕了畫面：第 3 個元素超出螢幕邊界（原話：元素 #2：out_of_bounds）")])
        ok = tr.feed(self.tool("Bash", {"command": "bin/weave vibe check"}, "t2") + [] if False else self.tool("Bash", {"command": "bin/weave vibe check"}, "t2"))
        out = tr.feed(self.result("結論：通過（模擬節點讀回，不是真機）", "t2"))
        self.assertEqual(out[0]["lvl"], "ok")

    def test_blocked_call_is_shown_as_blocked(self):
        tr = events.Translator("foo")
        tr.feed(self.tool("Write", {"file_path": "/etc/x"}))
        out = tr.feed(self.result("vibe 權限：只能寫 foo/ 裡的檔案，不能寫 /etc/x", err=True))
        self.assertEqual((out[0]["kind"], out[0]["lvl"]), ("blocked", "warn"))
        self.assertIn("被擋下", out[0]["text"])
        out = tr.feed(self.result("PreToolUse:Bash hook error: vibe 權限：只能執行 bin/weave 的子指令，不能執行 ls", err=True))
        self.assertEqual(out[0]["text"], "被擋下（權限只開給這個小專案）：只能執行 bin/weave 的子指令，不能執行 ls")

    def test_garbage_messages_are_ignored(self):
        tr = events.Translator("foo")
        for m in ({}, {"type": "rate_limit_event"}, {"type": "assistant", "message": {}}, {"type": "user", "message": {"content": "x"}}):
            self.assertEqual(tr.feed(m), [])


if __name__ == "__main__":
    unittest.main()
