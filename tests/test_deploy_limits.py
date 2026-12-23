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

    def test_who_waited_is_told_what_the_change_came_to(self):
        """The app's process takes its time to end. The wait is over as soon as somebody removes, stops, replaces or tries the app again, but the answer must tell the state after that, not the one it had."""
        async def go(change, seen):
            async with ProdEnv() as env:
                env.repo.commit("silent", "silent", toml=SHOW_TOML % "silent", lua=SILENT_LUA)
                await env.add_node("e1")
                waiting = asyncio.create_task(env.deploy("silent", ["e1"], wait=100.0))
                await self._running(env, "silent")
                old, ending, go_on = env.deployer.runs["silent"], asyncio.Event(), asyncio.Event()
                end = old.host.stop

                async def slow():
                    ending.set()
                    await go_on.wait()
                    await end()
                old.host.stop = slow
                changing = asyncio.create_task(change(env, old))
                await asyncio.wait_for(ending.wait(), 30)
                await asyncio.sleep(0.2)                                # the waiter looks every 0.05 s
                early = waiting.done()
                go_on.set()
                r = await asyncio.wait_for(waiting, 30)
                await changing
                self.assertTrue(r["ok"], r)
                self.assertTrue(seen(r["deployment"]), r["deployment"])
                self.assertFalse(early, "answered before the change was done")

        async def replace(env, _):
            env.repo.commit("silent", "again", toml=SHOW_TOML % "silent", lua=SILENT_LUA + "\n-- 2")
            self.assertTrue((await env.deploy("silent", ["e1"], wait=0.0))["ok"])
        changes = {
            "remove": (lambda env, _: env.call("remove", app="silent"), lambda d: d is None),
            "stop": (lambda env, _: env.call("stop", app="silent"), lambda d: d["state"] == "stopped"),
            "retry": (lambda env, _: env.call("retry", app="silent", wait=0.0), lambda d: d["state"] == "applying"),
            "replace": (replace, lambda d: d["subject"] == "again"),
            "fault": (lambda env, old: env.deployer._fault(old, "broken"), lambda d: d["state"] == "faulted"),
        }
        for name, (change, seen) in changes.items():
            with self.subTest(name):
                run(go(change, seen))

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


class ReadBackTests(Base):
    def test_the_picture_of_a_version_that_was_replaced_is_no_evidence_of_the_new_one(self):
        """Version 1 is being read back when version 2 is installed; version 2 never draws."""
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                node = await env.add_node("e1")
                handler, reading, go_on = node.client.rpc_handler, asyncio.Event(), asyncio.Event()

                async def slow(source, req):
                    if req["method"] == "snapshot":
                        reading.set()
                        await go_on.wait()
                    r = handler(source, req)
                    return await r if asyncio.iscoroutine(r) else r
                node.client.rpc_handler = slow
                first = asyncio.create_task(env.deploy("hello", ["e1"], wait=20.0))
                await reading.wait()
                env.repo.commit("hello", "silent now", toml=SHOW_TOML % "hello", lua=SILENT_LUA)
                r = await env.deploy("hello", ["e1"], wait=0.0)
                self.assertTrue(r["ok"], r)
                go_on.set()
                await first
                for _ in range(20):
                    await asyncio.sleep(0.05)
                self.assertEqual(env.deployer.data["deployments"]["hello"]["evidence"], {})
        run(go())


class WordTests(Base):
    def test_an_app_that_needs_a_kind_that_is_gone_says_so(self):
        """The Hub started again without the plugin that brought it: the sentence is written for people, so the answer is the sentence and not the number of an entry in a log."""
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("hello", "one")
                await env.add_node("e1")
                await env.deploy("hello", ["e1"])
                toml = env.deployer.state.version_dir("hello", env.deployer.data["deployments"]["hello"]["version"]) / "app.toml"
                toml.chmod(0o600)
                toml.write_text(toml.read_text().replace("display.scene", "other.kind"))
                env.deployer._specs.clear()
                for method, args in (("retry", {}), ("set_settings", {"values": {}})):
                    with self.assertRaises(RpcError) as cm:
                        await env.call(method, app="hello", **args)
                    self.assertIn("other.kind", str(cm.exception), method)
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

    def test_a_long_one_that_is_stored_already_does_not_keep_anybody_out(self):
        """A Hub that stored it before there was a limit: the list of the apps still fits into one message, says which setting is cut, and the setting can be reset."""
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("old", "old", toml=SHOW_TOML % "old" + OLD_SETTINGS, lua=SHOW_LUA % ("a", "a"))
                await env.add_node("e1")
                await env.deploy("old", ["e1"])
                stored = env.deployer.data["deployments"]["old"]["settings"]
                stored.update(title="x" * 1_100_000, rate=2.5)
                for s in ((await env.status("old"))["settings"], (await env.call("check", app="old"))["settings"], (await env.deploy("old", ["e1"]))["deployment"]["settings"]):
                    self.assertEqual((s["too_long"], s["overrides"]["rate"], s["effective"]["note"]), (["title"], 2.5, "b"))
                    self.assertLess(len(s["overrides"]["title"]) + len(s["effective"]["title"]), 1000)
                self.assertEqual(len(env.deployer.data["deployments"]["old"]["settings"]["title"]), 1_100_000, "only the answer is cut")
                self.assertTrue((await env.call("set_settings", app="old", reset=["title"]))["ok"])
                s = (await env.status("old"))["settings"]
                self.assertEqual((s["effective"]["title"], s["too_long"]), ("a", []))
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
