"""Shared by the model-research tests: a config that runs the fake agent, a temporary folder of my models, a script writer."""
import json
import os
import shutil
import tempfile
import unittest
import sys
from pathlib import Path
from unittest import mock

from tests.support import ROOT
from vibe import config as vconfig

PY = sys.executable
FAKE = str(ROOT / "tests" / "fake_board_agent.py")
DATA = ROOT / "tests" / "data" / "boardgen"
WIKI = "https://example.com/wiki/acme-epaper-2in9"


def fixture(name):
    return (DATA / name).read_text(encoding="utf-8")


def test_config(**research):
    cfg = vconfig.load()
    cfg["agent"]["argv"] = [PY, FAKE]
    cfg["agent"]["env_drop_prefixes"] = ["CLAUDE_CODE_", "CLAUDECODE"]
    cfg["board_research"].update({"timeout_seconds": 60, "max_turns": 100, "max_prefetch": 0, **research})      # no document download: tests never touch the network
    return cfg


GOOD_CALL = [{"fetch": WIKI, "doc": "acme-wiki.html"}, {"fetch": "https://example.com/files/ACME-EPAPER-2IN9-schematic-v1.1.pdf"},
             {"search": "ACME ePaper 2.9 datasheet"}, {"write_fixture": "complete.toml"}, {"result": "Revision V1.1, all fields sourced."}]


class BoardAiCase(unittest.TestCase):
    """A temporary workspace for my models and the fake agent's script. `self.script(call, call...)` sets what each agent call plays."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ew-boardai-test-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mine = self.tmp / "mine"
        self.work_root = self.tmp / "work"
        self.work_root.mkdir()
        for p in (mock.patch.dict(os.environ, {"EDGEWEAVE_BOARDS_DIR": str(self.mine), "FAKE_SCRIPT": str(self.tmp / "script.json")}),):
            p.start()
            self.addCleanup(p.stop)

    def script(self, *calls):
        (self.tmp / "script.json").write_text(json.dumps({"calls": [list(c) for c in calls]}), encoding="utf-8")

    def calls_made(self):
        """The records the fake agent left (needs keep_work=True)."""
        return []
