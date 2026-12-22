"""What one person asks of an install does not stop the installs of the others: the wait for a first picture holds nothing that others need, and a setting that is stored is never so long
that the list of the installed apps is more than one message holds."""
import asyncio
import unittest

from hub import deploy
from hub.client import RpcError
from tests.support import build
from tests.support_deploy import SHOW_LUA, SHOW_TOML, ProdEnv

SILENT_LUA = 'local weave = require "weave"\nweave.need("s")\n'                        # runs and never draws
OLD_SETTINGS = '[settings]\ntitle = "a"\nnote = "b"\nrate = 1.5\n'                     # `key = value`: no declaration, so no length of its own


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")


class WaitTests(Base):
    async def _others(self, env, waiting):
        """While `waiting` waits for a picture that does not come, another app is stopped and installed again; then the silent app is removed, and that ends the wait."""
        self.assertTrue((await env.call("stop", app="hello", timeout=20))["ok"])
        self.assertTrue((await env.deploy("hello", ["e2"]))["ok"])
        self.assertFalse(waiting.done())
        self.assertTrue((await env.call("remove", app="silent"))["ok"])
        return await waiting

    async def _running(self, env, app):
        while app not in env.deployer.runs or env.deployer.runs[app].host is None:
            await asyncio.sleep(0.02)

    def test_the_wait_for_a_picture_does_not_hold_the_installs_of_others(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                env.repo.commit("silent", "silent", toml=SHOW_TOML % "silent", lua=SILENT_LUA)
                await env.add_node("e1")
                await env.add_node("e2")
                await env.deploy("hello", ["e2"])
                waiting = asyncio.create_task(env.deploy("silent", ["e1"], wait=100.0))
                await self._running(env, "silent")
                r = await self._others(env, waiting)
                self.assertTrue(r["ok"], r)
                self.assertIsNone(r["deployment"])                     # it is not there any more
                await env.deploy("silent", ["e1"], wait=0.0)
                old = env.deployer.runs["silent"]
                waiting = asyncio.create_task(env.call("retry", app="silent", wait=100.0))
                while env.deployer.runs.get("silent") in (None, old):
                    await asyncio.sleep(0.02)
                await self._running(env, "silent")
                self.assertTrue((await self._others(env, waiting))["ok"])
        run(go())

    def test_nobody_waits_longer_than_the_limit(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("silent", "silent", toml=SHOW_TOML % "silent", lua=SILENT_LUA)
                await env.add_node("e1")
                was, deploy.MAX_WAIT = getattr(deploy, "MAX_WAIT", None), 0.2
                self.addCleanup(setattr, deploy, "MAX_WAIT", was)
                for wait in (1e9, float("inf"), float("nan"), -1.0):
                    r = await asyncio.wait_for(env.deploy("silent", ["e1"], wait=wait), 30)
                    self.assertTrue(r["ok"], r)
        run(go())


class SettingTests(Base):
    def test_a_setting_without_a_declaration_has_a_limit_too(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("old", "old", toml=SHOW_TOML % "old" + OLD_SETTINGS, lua=SHOW_LUA % ("a", "a"))
                await env.add_node("e1")
                r = await env.deploy("old", ["e1"], settings={"title": "x" * 700_000})
                self.assertEqual((r["ok"], r["code"]), (False, "bad_settings"))
                self.assertTrue((await env.deploy("old", ["e1"], settings={"title": "x" * 5000}))["ok"])
                for values in ({"title": "x" * 700_000}, {"note": "字" * 4000}, {"rate": float("inf")}, {"rate": float("nan")}):       # the second one: with what is stored already
                    r = await env.call("set_settings", app="old", values=values)
                    self.assertEqual((r["ok"], r["code"]), (False, "bad_settings"), values.keys())
                self.assertEqual((await env.status("old"))["settings"]["overrides"], {"title": "x" * 5000})
                self.assertTrue((await env.call("set_settings", app="old", values={"note": "字" * 4000, "title": "a"}))["ok"])
        run(go())

    def test_the_defaults_of_an_app_have_the_same_limit(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("old", "old", toml=SHOW_TOML % "old" + '[settings]\ntitle = "%s"\n' % ("x" * 700_000), lua=SHOW_LUA % ("a", "a"))
                await env.add_node("e1")
                r = await env.deploy("old", ["e1"])
                self.assertFalse(r["ok"])
                self.assertLess(len(str(r)), 5000)
        run(go())

    def test_a_long_one_that_is_stored_already_can_be_taken_back(self):
        """A Hub that stored it before there was a limit: the list of the apps does not fit into a message, the connection stays and the setting can be reset."""
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("old", "old", toml=SHOW_TOML % "old" + OLD_SETTINGS, lua=SHOW_LUA % ("a", "a"))
                await env.add_node("e1")
                await env.deploy("old", ["e1"])
                env.deployer.data["deployments"]["old"]["settings"]["title"] = "x" * 1_100_000
                with self.assertRaises(RpcError) as cm:
                    await env.call("status")
                self.assertTrue(str(cm.exception).startswith("too_large: "), str(cm.exception)[:200])
                self.assertTrue((await env.call("set_settings", app="old", reset=["title"]))["ok"])
                self.assertEqual((await env.status("old"))["settings"]["effective"]["title"], "a")
        run(go())


class TextTests(Base):
    def test_the_first_line_of_a_commit_is_cut(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one", msg="m" * 100_000)
                await env.add_node("e1")
                r = await env.deploy("hello", ["e1"])
                self.assertTrue(r["ok"], str(r)[:300])
                self.assertLess(len((await env.status("hello"))["subject"]), 300)
                self.assertLess(len((await env.call("versions", app="hello"))["versions"][0]["subject"]), 300)
        run(go())


if __name__ == "__main__":
    unittest.main()
