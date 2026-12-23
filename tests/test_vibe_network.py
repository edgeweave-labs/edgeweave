"""vibe 的「允許上網」粗粒度開關（config/vibe.toml 的 [network] enabled，預設關）。

關著：和以前一模一樣（WebSearch／WebFetch 在 deny、--tools 沒有網路工具、guard 拒絕網路工具與 weave fetch）。
開著：只多放行 WebSearch、WebFetch（不連內網）與 `bin/weave fetch <url> -o <自己>/assets/<檔>`；其他沙箱規則不放寬。
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import sys
from pathlib import Path

from tests.support import ROOT
from vibe import agent, config
from vibe.guard import Deny, Guard

PY = sys.executable
BASE_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash"]
FETCH = "bin/weave fetch https://1.1.1.1/claude.svg -o foo/assets/claude.svg"


def _guard(root, network):
    try:
        return Guard(root, "foo", network=network)
    except TypeError as e:
        raise AssertionError("Guard 要能用 network= 開關建立：%s" % e) from None


class GuardNetworkTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ew-net-", dir="/var/tmp")).resolve()
        for d in ("foo/assets", "bar/assets", "out/vibe/foo", "hub", "bin"):
            (self.root / d).mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def no(self, g, tool, **inp):
        with self.assertRaises(Deny, msg="%s %r 應該被擋" % (tool, inp)):
            g.decide(tool, inp)

    def test_off_is_the_old_sandbox(self):
        for g in (Guard(self.root, "foo"), _guard(self.root, False)):
            self.no(g, "WebSearch", query="claude logo svg")
            self.no(g, "WebFetch", url="https://1.1.1.1/", prompt="x")
            self.no(g, "Bash", command=FETCH)

    def test_on_allows_search_fetch_and_weave_fetch_to_own_assets(self):
        g = _guard(self.root, True)
        g.decide("WebSearch", {"query": "claude logo svg simple icons"})
        g.decide("WebFetch", {"url": "https://1.1.1.1/icons", "prompt": "find the svg url"})
        g.decide("Bash", {"command": FETCH})
        g.decide("Bash", {"command": "bin/weave fetch https://1.1.1.1/a.png -o %s" % (self.root / "foo/assets/a.png")})

    def test_on_still_refuses_internal_addresses(self):
        g = _guard(self.root, True)
        for url in ("http://127.0.0.1:8770/", "http://localhost:8770/api", "http://%s/" % ".".join(("192", "168", "1", "2")), "http://%s/a.png" % ".".join(("10", "0", "0", "1")),
                    "http://%s/" % ".".join(("100", "64", "1", "1")), "http://[::1]/", "file:///etc/passwd", "ftp://1.1.1.1/a.png"):
            self.no(g, "WebFetch", url=url, prompt="x")
            self.no(g, "Bash", command="bin/weave fetch %s -o foo/assets/a.png" % url)

    def test_on_fetch_output_only_in_own_assets(self):
        g = _guard(self.root, True)
        for out in ("foo/main.lua", "foo/a.svg", "bar/assets/a.svg", "out/vibe/foo/a.svg",
                    "foo/assets/../main.lua", "/var/tmp/a.svg", "foo/.vibe/a.svg"):
            self.no(g, "Bash", command="bin/weave fetch https://1.1.1.1/a.svg -o %s" % out)
        self.no(g, "Bash", command="bin/weave fetch https://1.1.1.1/a.svg")              # 一定要 -o

    def test_on_does_not_loosen_the_rest(self):
        g = _guard(self.root, True)
        self.no(g, "Task", prompt="x")
        self.no(g, "Agent", prompt="x")
        self.no(g, "Write", file_path=str(self.root / "bar/main.lua"))
        self.no(g, "Write", file_path=str(self.root / "hub/x.py"))
        self.no(g, "Read", file_path=str(self.root / "out/vibe/foo/hub.json"))
        self.no(g, "Bash", command=FETCH + "; rm -rf foo")
        self.no(g, "Bash", command="curl https://1.1.1.1/a.svg -o foo/assets/a.svg")
        self.no(g, "Bash", command="bin/weave pool --demo")

    def run_hook(self, args, tool, inp):
        ev = {"tool_name": tool, "tool_input": inp, "cwd": str(self.root)}
        env = {"EW_VIBE_ROOT": str(self.root), "EW_VIBE_APP": "foo", "PATH": os.environ["PATH"]}
        r = subprocess.run([PY, str(ROOT / "vibe/guard.py"), *args], input=json.dumps(ev), capture_output=True, text=True,
                           env=env, timeout=30)
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"]

    def test_hook_flag_turns_network_on(self):
        self.assertEqual(self.run_hook([], "WebSearch", {"query": "x"}), "deny")
        self.assertEqual(self.run_hook([], "Bash", {"command": FETCH}), "deny")
        self.assertEqual(self.run_hook(["--network"], "WebSearch", {"query": "x"}), "allow")
        self.assertEqual(self.run_hook(["--network"], "Bash", {"command": FETCH}), "allow")
        self.assertEqual(self.run_hook(["--network"], "Task", {"prompt": "x"}), "deny")


class AgentNetworkTests(unittest.TestCase):
    def build(self, enabled):
        cfg = config.load()
        self.assertIn("network", cfg, "config 要有 [network] 段")
        cfg["network"]["enabled"] = enabled
        return agent.build_command(cfg, root=ROOT, code_root=ROOT, app="foo", session="s-1", prompt="哈囉")

    @staticmethod
    def flag(argv, name):
        return argv[argv.index(name) + 1]

    def test_config_switch_defaults_off(self):
        self.assertIn("network", config.load(), "config 要有 [network] 段")
        self.assertIs(config.load()["network"]["enabled"], False)
        self.assertIs(config.load("/nonexistent/vibe.toml")["network"]["enabled"], False)
        d = Path(tempfile.mkdtemp(dir="/var/tmp"))
        try:
            (d / "v.toml").write_text("[network]\nenabled = true\n")
            self.assertIs(config.load(d / "v.toml")["network"]["enabled"], True)
            (d / "v.toml").write_text("[network]\nenabled = \"yes\"\n")
            with self.assertRaises(config.ConfigError):
                config.load(d / "v.toml")
        finally:
            shutil.rmtree(d)

    def test_off_command_is_unchanged(self):
        argv, _ = self.build(False)
        self.assertEqual(self.flag(argv, "--tools"), ",".join(BASE_TOOLS))
        s = json.loads(self.flag(argv, "--settings"))
        for tool in ("WebFetch", "WebSearch", "Task", "Agent"):
            self.assertIn(tool, s["permissions"]["deny"])
        self.assertTrue(s["hooks"]["PreToolUse"][0]["hooks"][0]["command"].endswith("vibe/guard.py"))
        self.assertNotIn("weave fetch", self.flag(argv, "--append-system-prompt"))

    def test_on_adds_only_the_network_tools(self):
        argv, _ = self.build(True)
        tools = self.flag(argv, "--tools").split(",")
        self.assertEqual(sorted(tools), sorted(BASE_TOOLS + ["WebSearch", "WebFetch"]))
        s = json.loads(self.flag(argv, "--settings"))
        deny = s["permissions"]["deny"]
        self.assertNotIn("WebSearch", deny)
        self.assertNotIn("WebFetch", deny)
        for tool in ("Task", "Agent"):
            self.assertIn(tool, deny)
        self.assertTrue(any(d.endswith("/hub.json)") for d in deny))
        self.assertEqual(s["permissions"]["allow"], ["Read", "Glob", "Grep"])
        cmd = s["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertTrue(cmd.endswith("vibe/guard.py --network"), cmd)
        system = self.flag(argv, "--append-system-prompt")
        self.assertIn("weave fetch", system)
        self.assertIn("搜尋", system)

    def test_spec_documents_the_switch(self):
        text = (ROOT / "docs/guides/vibe-mode.md").read_text(encoding="utf-8")
        self.assertIn("[network]", text)
        self.assertIn("weave fetch", text)


if __name__ == "__main__":
    unittest.main()
