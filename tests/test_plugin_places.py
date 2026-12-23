"""The places a plugin can fill with a whole feature (docs/guides/write-a-plugin.md): devices to try apps on, a command, a part of the workbench, texts.
Without a plugin every one of them is empty and nothing hints at what could be there; the test plugin (tests/plugin_tryout/) fills all of them."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import i18n
import plugins
from cli import main as cli_main
from hub.client import RpcError
from plugins import tryout
from plugins.offers import PLAIN
from tests.support import ROOT, build
from tests.support_deploy import EPAPER, TOKEN
from tests.test_cli_reference import verbs
from tests.test_hub_devices import DevEnv
from tests.test_workbench import Http
from tests.paths import TEST_BOARDS
from vibe import guard
from vibe.trials import Trials
from workbench import part, server
from workbench.core import Workbench

BENCH = ROOT / "tests" / "plugin_tryout"
SIM_WORDS = ("sim", "demo", "mock", "press", "set")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


def cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            rc = cli_main.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue()


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/libweave_scene.so")
        build("build/weave-rt")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-places-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(plugins.configure)

    async def page(self, env, fn):
        """fn(http) with a workbench attached to the Hub of `env`."""
        wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}, TEST_BOARDS, "attached")
        await wb.start()
        srv = server.build(wb)
        await srv.start()
        try:
            return await fn(Http(srv.port))
        finally:
            await srv.stop()
            await wb.stop()


class NothingThere(Case):
    def setUp(self):
        super().setUp()
        plugins.configure()

    def test_an_install_is_not_tried_first_and_says_so(self):
        async def go():
            async with DevEnv(sim_check=True) as env:
                await env.add_node("e1", EPAPER)
                env.repo.show_app("clock", "hi")
                r = await env.deploy("clock", ["e1"])
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["check"]["sim_check"]["state"], "skipped")
                self.assertTrue(r["check"]["sim_check"]["why"], "the reason is given")
                self.assertFalse(env.deployer.tryout.has("e1"))
                for method in ("sim_add", "sim_remove", "sim_wake"):
                    with self.assertRaisesRegex(RpcError, "method"):
                        await env.tool.rpc(env.tool.hub_id, "devices", method, {})
        run(go())

    def test_the_page_has_no_part_and_no_address_of_one(self):
        async def go():
            async with DevEnv() as env:
                async def look(http):
                    self.assertEqual(await http.gj("/parts.json"), (200, {"scripts": [], "styles": []}))
                    self.assertEqual((await http.get("/part/bench/bench.js"))[0], 404)
                    self.assertEqual((await http.get("/api/bench"))[0], 404)
                    for path in ("/api/inject", "/api/touch", "/api/sim/add", "/api/sim/remove", "/api/add/sim"):
                        self.assertEqual((await http.post(path, {}))[0], 404, path)
                await self.page(env, look)
        run(go())

    def test_weave_has_no_command_about_devices_that_are_not_there(self):
        have = verbs(cli_main.parser())
        self.assertEqual([w for w in SIM_WORDS if w in have], [])
        self.assertNotEqual(cli("press", "x", "y")[0], 0)

    def test_vibe_checks_without_a_device(self):
        app = self.tmp / "clock"
        app.mkdir()
        (app / "app.toml").write_text('id = "clock"\nsummary = "x"\n[needs.s]\nkind = "display.scene"\ncount = "all"\n')
        (app / "main.lua").write_text("local x = = 1\n")
        res, lines = run(tryout.check_app("clock", app, self.tmp / "out", str(self.tmp / "no-hub.json"), True, 5))      # no Hub is needed
        self.assertFalse(res["ok"])
        self.assertTrue(any("main.lua:1" in ln for ln in lines), lines)
        (app / "main.lua").write_text("local x = 1\n")
        self.assertTrue(run(tryout.check_app("clock", app, self.tmp / "out", str(self.tmp / "no-hub.json"), True, 5))[0]["ok"])
        self.assertIs(type(tryout.trials(None)), Trials)
        self.assertEqual(Trials.commands, {}, "the agent has no command that needs a device")


class WithTheBench(Case):
    def setUp(self):
        super().setUp()
        plugins.configure(plugins=[BENCH])
        self.assertEqual([p.id for p in plugins.discover().loaded], ["bench"], plugins.discover().rejected)
        from plugins import extensions
        extensions.load()
        from bench_plugin import bench
        bench.events.clear()
        self.bench = bench

    def test_the_hub_starts_the_devices_and_tries_a_version_before_its_install(self):
        async def go():
            async with DevEnv(sim_check=True) as env:
                self.assertEqual(self.bench.events, ["start"])
                self.assertEqual((await env.tool.rpc(env.tool.hub_id, "devices", "sim_add", {"board": EPAPER}))["name"], "bench-1")
                await env.add_node("e1", EPAPER)
                env.repo.show_app("clock", "BAD")
                r = await env.deploy("clock", ["e1"])
                self.assertEqual((r["ok"], r["code"]), (False, "sim_failed"), r)
                self.assertIn(("check", "clock", ["e1"]), self.bench.events)
                env.repo.show_app("clock", "good")
                r = await env.deploy("clock", ["e1"])
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["check"]["sim_check"]["state"], "ran")
            self.assertEqual(self.bench.events[-1], "stop")
        run(go())

    def test_the_page_loads_the_part_and_only_the_files_it_names(self):
        async def go():
            async with DevEnv() as env:
                async def look(http):
                    self.assertEqual(await http.gj("/parts.json"), (200, {"scripts": ["/part/bench/bench.js"], "styles": []}))
                    st, js = await http.get("/part/bench/bench.js")
                    self.assertEqual((st, b"Parts.add" in js), (200, True))
                    self.assertEqual((await http.get("/part/bench/secret.txt"))[0], 404)
                    self.assertEqual(await http.gj("/api/bench"), (200, {"name": "bench-1"}))
                await self.page(env, look)
        run(go())
        self.assertEqual(part.kind("GET", "/api/bench"), PLAIN)

    def test_its_command_and_texts(self):
        self.assertIn("bench", verbs(cli_main.parser()))
        self.assertEqual(cli("bench", "--loud"), (3, i18n.t("bench.on", i18n.cli_lang(), name="bench-1").upper() + "\n"))
        self.assertEqual(i18n.t("bench.on", "zh-TW", name="x"), "測試台上：x")
        self.assertEqual(i18n.t("nav.devices", "en"), "Devices", "a plugin adds texts, it does not change the platform's")
        plugins.configure()
        self.assertEqual(i18n.t("bench.on", "en"), "bench.on", "without the plugin its texts are gone")

    def test_vibe_runs_on_its_device_and_the_agent_gets_its_command(self):
        async def go():
            async with DevEnv() as env:
                app = self.tmp / "clock"
                app.mkdir()
                hub_json = self.tmp / "hub.json"
                # A Hub file the Hub-file rules trust: this process is alive and this port answers (it is env's Hub).
                hub_json.write_text(json.dumps({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN, "pid": os.getpid()}))
                self.assertEqual((await tryout.check_app("clock", app, self.tmp / "out", str(hub_json), True, 5))[1], ["ran on bench-1"])
                t = tryout.trials(None)
                guard.Guard(ROOT, "clock", commands=t.commands).check_bash("bin/weave bench")
                with self.assertRaises(guard.Deny):
                    guard.Guard(ROOT, "clock").check_bash("bin/weave bench")
        run(go())


if __name__ == "__main__":
    unittest.main()
