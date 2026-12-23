"""Acceptance tests for the optional vibe agent: `weave doctor` stays green and
`weave ui` opens without it.

A vibe agent (`claude`) is only needed for "say one sentence to build an
app". Without one the workbench opens anyway (that part is simply not
mounted), and the home page shows no box that would answer 404.
"""
import asyncio
import json
import os
import re
import subprocess
import tempfile
import unittest
import sys
import urllib.request
from pathlib import Path
from unittest import mock

from tests.support import ROOT, build
from workbench import session

WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]


class VibePreflightTests(unittest.TestCase):
    def _doctor(self, path_env):
        env = dict(os.environ, PATH=path_env, EDGEWEAVE_LANG="zh-TW")
        r = subprocess.run(WEAVE + ["doctor", "--json"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
        return r.returncode, json.loads(r.stdout)

    def test_doctor_stays_green_when_vibe_agent_not_in_path(self):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        rc, data = self._doctor("/usr/bin:/bin")
        self.assertTrue(data["ok"], data)
        self.assertEqual(rc, 0, data)
        optional = [c for c in data["checks"] if c["status"] == "optional" and "claude" in (c["name"] + " " + c["detail"]).lower()]
        self.assertTrue(optional, data["checks"])
        self.assertFalse([c for c in data["checks"] if c["status"] == "missing"], data["checks"])

    def test_doctor_reports_ok_when_vibe_agent_in_path(self):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            fake = Path(d) / "claude"
            fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake.chmod(0o755)
            rc, data = self._doctor("%s:/usr/bin:/bin" % d)
            self.assertTrue(data["ok"], data)
            self.assertEqual(rc, 0, data)
            found = [c for c in data["checks"] if c["status"] == "ok" and "claude" in (c["name"] + " " + c["detail"]).lower()]
            self.assertTrue(found, data["checks"])

    def _run_ui(self, path, vibe):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            hub_file = Path(d) / "hub.json"
            ready_called = []
            said = []
            homes = []

            async def run_ui():
                import threading
                stop = asyncio.Event()
                loop = asyncio.get_running_loop()

                def on_ready(url, _info):
                    # The fetch runs on its own thread: a blocking read here would stall the loop that serves it.
                    ready_called.append(url)

                    def fetch():
                        try:
                            base = url.rstrip("/")
                            with urllib.request.urlopen(url, timeout=10) as r:
                                homes.append(r.read().decode("utf-8"))
                            try:
                                with urllib.request.urlopen(base + "/vibe.json", timeout=10) as r:
                                    homes.append(r.read().decode("utf-8"))
                            except urllib.error.HTTPError as e:
                                homes.append("vibe.json:%s" % e.code)
                            for name in ("vibe.js", "vibe.css"):
                                try:
                                    urllib.request.urlopen(base + "/" + name, timeout=10).read()
                                    homes.append(name + ":200")
                                except urllib.error.HTTPError as e:
                                    homes.append(name + ":%s" % e.code)
                        finally:
                            loop.call_soon_threadsafe(stop.set)

                    threading.Thread(target=fetch, daemon=True).start()

                await session.run(
                    host="127.0.0.1",
                    port=0,
                    hub_file=hub_file,
                    vibe=vibe,
                    say=lambda m: said.append(m),
                    ready=on_ready,
                    stop_event=stop,
                )

            with mock.patch.dict(os.environ, {"PATH": path}):
                asyncio.run(asyncio.wait_for(run_ui(), 30))
            return ready_called[0], said, homes           # [page, vibe.json, vibe.js status, vibe.css status]

    def test_workbench_ui_opens_when_vibe_agent_missing(self):
        """`weave ui` with no agent: the workbench opens, says vibe is off, and the
        home page loads no vibe script (no box that would answer 404)."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            ws = Path(d) / "apps"
            ws.mkdir()
            with mock.patch.dict(os.environ, {"EDGEWEAVE_WORKSPACE": str(ws)}):
                _url, said, (home, switch, js, css) = self._run_ui("/usr/bin:/bin", vibe=True)
        self.assertIsNone(re.search(r"vibe\.js(?!on)", home))   # the page is the same file either way: nothing to strip
        self.assertNotIn("vibe.css", home)
        self.assertEqual(json.loads(switch), {"scripts": [], "styles": []})
        self.assertEqual((js, css), ("vibe.js:404", "vibe.css:404"))
        self.assertTrue(any("claude" in m for m in said), said)

    def test_workbench_ui_loads_vibe_when_agent_present(self):
        """With an agent on PATH the home page keeps the sentence box: the switch names
        vibe.js/vibe.css and every named file is served."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            fake = Path(d) / "claude"
            fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake.chmod(0o755)
            ws = Path(d) / "apps"
            ws.mkdir()
            with mock.patch.dict(os.environ, {"EDGEWEAVE_WORKSPACE": str(ws)}):
                _url, _said, (home, switch, js, css) = self._run_ui("%s:/usr/bin:/bin" % d, vibe=True)
        self.assertIsNone(re.search(r"vibe\.js(?!on)", home))   # not hardcoded: the page asks /vibe.json first
        self.assertIn("/vibe.json", home)
        named = json.loads(switch)
        self.assertEqual(named, {"scripts": ["/vibe.js"], "styles": ["/vibe.css"]})
        self.assertEqual((js, css), ("vibe.js:200", "vibe.css:200"))

    def test_workbench_ui_allows_no_vibe_when_agent_missing(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            hub_file = Path(d) / "hub.json"
            ready_called = []

            async def run_ui():
                stop = asyncio.Event()
                await session.run(
                    host="127.0.0.1",
                    port=0,
                    hub_file=hub_file,
                    vibe=False,
                    say=lambda _m: None,
                    ready=lambda url, _info: (ready_called.append(url), stop.set()),
                    stop_event=stop,
                )

            with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                asyncio.run(asyncio.wait_for(run_ui(), 30))
            self.assertTrue(ready_called)
