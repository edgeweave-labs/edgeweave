"""What a process holds back when it runs the workbench for other people (plugins/offers.py, workbench/routes.py), and that nothing is different when it does not."""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import plugins
from hub.deploystate import default_state_dir
from plugins import offers
from tests.support import ROOT
from tests.support_vibe import test_config
from vibe import agent, web as vibe_web
from vibe.engine import Engine
from workbench import routes, server, session
from workbench.boardjobs import BoardJobs
from workbench.core import Workbench
from workbench.httpd import Request, json_response

HUB = {"host": "127.0.0.1", "port": 1, "token": "t"}


class Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ew-offers-", dir="/var/tmp")
        self.addCleanup(t.cleanup)
        self.addCleanup(offers.everything)
        self.dir = Path(t.name)
        self.started = self.dir / "started"
        self.cfg = test_config()
        self.cfg["agent"]["argv"] = [sys.executable, "-c", "open(%r, 'w')" % str(self.started)]

    def only(self, *kinds):
        offers.only(kinds, self.dir / "own")

    def workbench(self):
        """The whole workbench as `weave ui` builds it, with the pages of vibe."""
        wb = Workbench(HUB, [])
        wb.board_jobs = BoardJobs(cfg=self.cfg, workroot=str(self.dir))
        srv = server.build(wb)
        (self.dir / "ws").mkdir(exist_ok=True)
        vibe_web.mount(srv, Engine(self.dir / "ws", cfg=self.cfg, code_root=ROOT))
        return srv

    async def ask(self, srv, method, path, body=None):
        from workbench.httpd import HttpError
        try:
            return (await srv._dispatch(Request(method, path, {}, {}, json.dumps(body or {}).encode()))).status
        except HttpError as e:
            return e.status


class HostSettings(Case):
    async def test_the_host_services_read_nothing_of_the_person_who_runs_it(self):
        from hostnode import ha, hostactions, photoinbox, photos, photoweb_source
        places = {"EDGEWEAVE_HOST_ACTIONS_CONFIG": hostactions.default_config_path, "EDGEWEAVE_HA_CONFIG": ha.default_config_path, "EDGEWEAVE_HA_SANDBOX": ha.default_sandbox_path,
                  "EDGEWEAVE_HA_ENV": ha.default_env_path,
                  "EDGEWEAVE_PHOTOS_DIR": photos.photos_dir, "EDGEWEAVE_PHOTO_WEB_DIR": photoweb_source.cache_dir, photoinbox.ENV: photoinbox.inbox_dir}
        with mock.patch.dict(os.environ, {k: str(self.dir / "theirs" / k) for k in places}):
            for k, f in places.items():
                self.assertEqual(f(), self.dir / "theirs" / k)
            self.only()
            for k, f in places.items():
                self.assertTrue(f().is_relative_to(self.dir / "own"), k)
        with mock.patch.dict(os.environ, {k: "" for k in places}):
            for k, f in places.items():
                self.assertTrue(f().is_relative_to(self.dir / "own"), k)


class Routes(Case):
    def test_every_route_is_in_the_table_and_the_table_has_no_others(self):
        have = {(m, rx.pattern[1:-1]) for m, rx, _ in self.workbench().routes}
        self.assertEqual(set(), have - set(routes.KIND), "say what kind it is in workbench/routes.py")
        self.assertEqual(set(), set(routes.KIND) - have, "this route is gone")
        self.assertEqual(set(), set(routes.KIND.values()) - set(offers.KINDS) - {offers.PLAIN})

    async def test_one_that_nobody_has_classified_is_held_back(self):
        srv = self.workbench()

        @srv.route("GET", "/api/new-thing")
        async def new(req):
            return json_response({})
        self.assertEqual(200, await self.ask(srv, "GET", "/api/new-thing"))
        self.only(*offers.KINDS)
        self.assertEqual(404, await self.ask(srv, "GET", "/api/new-thing"))

    async def test_only_the_kinds_that_are_offered_answer(self):
        srv = self.workbench()
        asked = {"agent": ("GET", "/api/vibe/state"), "lan": ("GET", "/api/launcher/apps"), "machine": ("POST", "/api/add/usb"), offers.PLAIN: ("GET", "/api/state")}
        everything = {k: await self.ask(srv, *a) for k, a in asked.items()}
        self.assertEqual({"agent": 200, "lan": 400, "machine": 409, offers.PLAIN: 200}, everything)         # reached: they answer, or say what is missing
        for kinds in ((), ("agent",), ("lan", "machine")):
            self.only(*kinds)
            for k, a in asked.items():
                self.assertEqual(everything[k] if k in (*kinds, offers.PLAIN) else 404, await self.ask(srv, *a), (kinds, k))

    def test_a_kind_that_does_not_exist_is_a_mistake(self):
        with self.assertRaises(ValueError):
            self.only("agents")
        self.assertFalse(offers.limited())


class Agents(Case):
    async def run_agent(self):
        return await agent.Runner().run(self.cfg["agent"]["argv"], None, dict(os.environ), self.dir, lambda m: None, 20, 5)

    async def test_no_way_to_start_one(self):
        """Not only through the routes: whoever asks inside the process is refused where agents start."""
        self.cfg["naming"].update(enabled=True, argv=self.cfg["agent"]["argv"])
        (self.dir / "ws").mkdir()
        engine, jobs = Engine(self.dir / "ws", cfg=self.cfg, code_root=ROOT), BoardJobs(cfg=self.cfg, workroot=str(self.dir))
        self.only("lan", "machine")
        with self.assertRaises(offers.NotOffered):
            await self.run_agent()
        with self.assertRaises(offers.NotOffered):
            await engine._slug_from_agent("a clock")
        with self.assertRaises(offers.NotOffered):
            jobs.start("Board", [], [("a.txt", b"x")])
        self.assertFalse(jobs.available())
        with self.assertRaises(offers.NotOffered):
            await session.run(hub_file=str(self.dir / "hub.json"), vibe=True, say=lambda m: None)
        self.assertFalse(self.started.exists())
        offers.everything()
        await self.run_agent()
        self.assertTrue(self.started.exists())
        self.assertTrue(jobs.available())

    def test_agents_start_in_one_place(self):
        """A second way to start a program from the workbench, vibe or the model research has to be looked at: does it go through vibe/agent.py start()?"""
        starts = re.compile(r"create_subprocess_(?:exec|shell)|subprocess\.(?:run|Popen|call|check_\w+)|os\.(?:system|exec\w+|spawn\w+|popen)\(")
        found = {}
        for d in ("workbench", "vibe", "boardai", "plugins"):
            for p in sorted((ROOT / d).glob("*.py")):
                n = len(starts.findall(p.read_text(encoding="utf-8")))
                if n:
                    found["%s/%s" % (d, p.name)] = n
        self.assertEqual({"vibe/agent.py": 1, "vibe/check.py": 1, "vibe/store.py": 2}, {k: v for k, v in found.items() if k != "plugins/gitsource.py"})       # store.py (its git() and the newest commit, `edited`) and gitsource.py: git; check.py: weave-rt --syntax

    def test_no_firmware_is_built_or_written(self):
        from cli import adddevice, device
        model = next(iter(device.BOARDS.values()))["board"] if device.BOARDS else None
        flasher = mock.Mock()
        self.only("agent", "lan")
        with self.assertRaises(offers.NotOffered):
            adddevice.run_usb(flasher, "k", "e", None, lambda ev: None)
        self.assertEqual([], flasher.mock_calls)
        if model:
            self.assertFalse(adddevice.usb_support(model)["supported"])


class Folders(Case):
    def test_the_settings_of_the_person_who_runs_it_are_not_read(self):
        theirs = self.dir / "theirs"
        (theirs / "plug").mkdir(parents=True)
        (theirs / "plug/plugin.toml").write_text('id = "theirs"\nrequires_contract = 0\n')
        (theirs / "edgeweave.toml").write_text('plugins = ["%s/plug"]\nworkspace = "%s/apps"\nboards_dir = "%s/models"\n' % (theirs, theirs, theirs))
        env = {"EDGEWEAVE_CONFIG": str(theirs / "edgeweave.toml"), "EDGEWEAVE_STATE_DIR": str(theirs / "state"), "HOME": str(theirs), "EDGEWEAVE_WORKSPACE": str(theirs / "apps2")}
        with mock.patch.dict(os.environ, env):
            for k in ("EDGEWEAVE_PLUGINS", "EDGEWEAVE_BOARDS", "EDGEWEAVE_BOARDS_DIR"):
                os.environ.pop(k, None)
            plugins.reset()

            def everything():
                return [plugins.loaded_ids(), plugins.workspace_dir(), plugins.boards_dir(), plugins.secrets_dir(), plugins.board_pack_paths(), default_state_dir()]
            before = everything()
            self.assertEqual([["theirs"], theirs / "apps2", theirs / "models"], before[:3])
            self.only()
            own = self.dir / "own"
            self.assertEqual([[], own / "apps", own / "boards", own / "secrets", [], own / "state"], everything())
            self.assertNotIn(str(theirs), json.dumps(plugins.effective_settings()))
            (own / "edgeweave.toml").write_text('workspace = "%s/elsewhere"\n' % own)           # the program's own settings
            self.assertEqual(own / "elsewhere", plugins.workspace_dir())
            offers.everything()
            self.assertEqual(before, everything())
        plugins.reset()

    def test_a_running_hub_is_used_only_when_it_has_no_plugins_of_its_own(self):
        offers.check_hub({})                                          # on your own computer: any Hub
        self.only(*offers.KINDS)
        for info, says in (({}, "does not say"), ({"plugins": None}, "does not say"), ({"plugins": ["home"]}, "home")):
            with self.assertRaisesRegex(offers.NotOffered, says):
                offers.check_hub(info)
        offers.check_hub({"plugins": []})

    async def test_the_workbench_asks_before_it_connects(self):
        self.only()
        with self.assertRaises(offers.NotOffered):
            await Workbench(dict(HUB, plugins=["home"]), [], "attached")._attach(dict(HUB, plugins=["home"]))

    def test_a_hub_says_which_plugins_it_runs_with(self):
        demo = str(ROOT / "tests" / "plugin_demo")
        for extra in ([], ["--production", "--state-dir", str(self.dir / "live")]):
            file = self.dir / "live" / "hub.json" if extra else self.dir / "hub.json"
            p = subprocess.Popen([sys.executable, "bin/weave", "--hub-file", str(file), "hub", "--trace", str(self.dir / "t.jsonl"), *extra], cwd=ROOT, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, env={**os.environ, "EDGEWEAVE_PLUGINS": demo})
            try:
                end = time.monotonic() + 30
                while time.monotonic() < end and not (file.exists() and file.stat().st_size):
                    time.sleep(0.05)
                self.assertEqual(["demo"], json.loads(file.read_text())["plugins"])
            finally:
                p.terminate()
                p.wait(20)


if __name__ == "__main__":
    unittest.main()
