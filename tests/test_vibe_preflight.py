"""Acceptance tests for vibe agent preflight in `weave doctor` and `weave ui`."""
import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import ROOT, build
from workbench import session

WEAVE = ["/usr/bin/python3", str(ROOT / "bin" / "weave")]


class VibePreflightTests(unittest.TestCase):
    def _doctor(self, path_env):
        env = dict(os.environ, PATH=path_env, EDGEWEAVE_LANG="zh-TW")
        r = subprocess.run(WEAVE + ["doctor", "--json"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
        return r.returncode, json.loads(r.stdout)

    def test_doctor_reports_missing_when_vibe_agent_not_in_path(self):
        rc, data = self._doctor("/usr/bin:/bin")
        self.assertFalse(data["ok"], data)
        self.assertNotEqual(rc, 0, data)
        missing = [c for c in data["checks"] if c["status"] == "missing" and "claude" in (c["name"] + " " + c["detail"]).lower()]
        self.assertTrue(missing, data["checks"])

    def test_doctor_reports_ok_when_vibe_agent_in_path(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            fake = Path(d) / "claude"
            fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake.chmod(0o755)
            _, data = self._doctor(f"{d}:/usr/bin:/bin")
            found = [c for c in data["checks"] if c["status"] == "ok" and "claude" in (c["name"] + " " + c["detail"]).lower()]
            self.assertTrue(found, data["checks"])

    def test_workbench_ui_fails_fast_when_vibe_agent_missing(self):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            ws = Path(d) / "apps"
            ws.mkdir()
            hub_file = Path(d) / "hub.json"
            ready_called = []

            async def run_ui():
                stop = asyncio.Event()
                await session.run(
                    host="127.0.0.1",
                    port=0,
                    hub_file=hub_file,
                    apps=(),
                    watch=False,
                    seed=False,
                    defaults=False,
                    vibe=True,
                    say=lambda _m: None,
                    ready=lambda url, _info: (ready_called.append(url), stop.set()),
                    stop_event=stop,
                )

            with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin", "EDGEWEAVE_WORKSPACE": str(ws)}):
                with self.assertRaises(Exception) as ctx:
                    asyncio.run(asyncio.wait_for(run_ui(), 10))
            self.assertFalse(ready_called, "workbench started even though vibe agent was missing")
            self.assertIn("claude", str(ctx.exception))

    def test_workbench_ui_allows_no_vibe_when_agent_missing(self):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            hub_file = Path(d) / "hub.json"
            ready_called = []

            async def run_ui():
                stop = asyncio.Event()
                await session.run(
                    host="127.0.0.1",
                    port=0,
                    hub_file=hub_file,
                    apps=(),
                    watch=False,
                    seed=False,
                    defaults=False,
                    vibe=False,
                    say=lambda _m: None,
                    ready=lambda url, _info: (ready_called.append(url), stop.set()),
                    stop_event=stop,
                )

            with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                asyncio.run(asyncio.wait_for(run_ui(), 10))
            self.assertTrue(ready_called)
