"""The workbench (`weave ui`) is the process that starts the vibe agent, so its service unit is the deployment source of the agent's PATH.

A service started by systemd gets a short PATH that does not hold the agent command (it usually lives in ~/.local/bin); a unit written by hand on the host
without `Environment=PATH=` made every round fail with "agent command not found". These tests keep a tracked example unit for the workbench in the
repository, check that its PATH line is the one the agent preflight (vibe/agent.py preflight) reads, and that the vibe guide points to it.
"""
import os
import re
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT
from vibe import agent as vibe_agent, config as vibe_config

EXAMPLE = ROOT / "docs" / "reference" / "weave-ui.service.example"
AGENT_DIR = "<directory that holds the agent command>"


def _service_lines(text):
    out, section = {}, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        k, _, v = line.partition("=")
        out.setdefault((section, k.strip()), []).append(v.strip())
    return out


def _unit_env(lines):
    env = {}
    for v in lines.get(("Service", "Environment"), []):
        v = v.strip('"')
        k, _, val = v.partition("=")
        env[k] = val
    return env


class WorkbenchServiceExampleTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(EXAMPLE.is_file(), "missing tracked deployment source for the workbench unit: %s" % EXAMPLE.relative_to(ROOT))
        self.text = EXAMPLE.read_text(encoding="utf-8")
        self.lines = _service_lines(self.text)

    def test_the_unit_starts_the_workbench_with_vibe(self):
        exec_start = " ".join(self.lines.get(("Service", "ExecStart"), []))
        self.assertRegex(exec_start, r"bin/weave\b.*\bui\b", exec_start)
        self.assertNotIn("--no-vibe", exec_start)

    def test_the_unit_sets_a_path_that_holds_the_agent_directory(self):
        env = _unit_env(self.lines)
        self.assertIn("PATH", env, "the workbench unit must set Environment=PATH=... (systemd's default PATH has no agent command)")
        parts = env["PATH"].split(":")
        self.assertIn(AGENT_DIR, parts, "the PATH of the unit must name the agent's directory as a placeholder: %r" % env["PATH"])
        self.assertIn("/usr/bin", parts, "the PATH of the unit must keep the system directories: %r" % env["PATH"])

    def test_the_preflight_finds_the_agent_with_the_unit_path(self):
        env = _unit_env(self.lines)
        cfg = vibe_config.load()
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            for cmd, _ in vibe_agent.preflight(cfg, env={"PATH": "/nonexistent"}):
                fake = Path(d) / os.path.basename(cmd)
                fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                fake.chmod(0o755)
            path = env.get("PATH", "").replace(AGENT_DIR, d)
            got = vibe_agent.preflight(cfg, env={"PATH": path})
            self.assertTrue(got)
            self.assertEqual([c for c, found in got if not found], [], "the unit's PATH does not reach the agent: %r" % path)

    def test_the_unit_holds_no_private_value(self):
        self.assertNotRegex(self.text, r"/(var/)?home/[a-z]", "use placeholders or %h, not a real home folder")
        self.assertNotRegex(self.text, r"\.ts\.net|\b(10|192\.168|172\.(1[6-9]|2\d|3[01]))\.\d+\.\d+", "no private address in an example")

    def test_the_vibe_guide_points_to_the_example(self):
        guide = (ROOT / "docs" / "guides" / "vibe-mode.md").read_text(encoding="utf-8")
        start = guide.split("## Start it", 1)[1].split("\n## ", 1)[0]
        self.assertIn("weave-ui.service.example", start)
        self.assertRegex(start, r"PATH")


if __name__ == "__main__":
    unittest.main()
