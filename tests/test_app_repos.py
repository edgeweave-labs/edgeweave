"""An app is a git repository of its own, from `weave app new` through a vibe round to what goes live: the new app is a repository with a first commit,
a vibe round adds a commit to that repository (and only to it), and the version that goes live is that commit. Fake agent, fake device (not a device)."""
import asyncio
import os
import subprocess
import unittest
import sys
from pathlib import Path

from tests.support import ROOT, build
from tests.support_deploy import EPAPER, ProdEnv
from tests.support_vibe import VibeEnv, app_toml, lua_ok

APP = "zz-e2e"


def git(app_dir, *args):
    return subprocess.run(["git", "-C", str(app_dir), *args], capture_output=True, text=True, check=True).stdout.strip()


def round_script(value):
    return [{"write": "app.toml", "content": app_toml(APP, "倒數")}, {"write": "main.lua", "content": lua_ok(value)},
            {"weave": ["vibe", "check"]}, {"result": "好了：%s" % value}]


class AppRepoLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def test_new_app_then_vibe_rounds_then_deploy_the_commit(self):
        async def go():
            async with VibeEnv(self) as venv:
                ws = venv.root
                env = {**os.environ, "EDGEWEAVE_WORKSPACE": str(ws)}
                r = subprocess.run([sys.executable, str(ROOT / "bin/weave"), "app", "new", APP], capture_output=True, text=True, env=env, cwd=ROOT)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                d = ws / APP
                first = git(d, "rev-parse", "HEAD")
                self.assertEqual(git(d, "rev-list", "--count", "HEAD"), "1")
                neighbour = git(ws / "neighbour", "rev-parse", "HEAD")

                venv.script(round_script(12), app=APP)
                await venv.engine.say(APP, "數字改成 12")
                self.assertEqual(await venv.wait_idle(APP), "idle")
                v1 = git(d, "rev-parse", "HEAD")
                self.assertNotEqual(v1, first)
                self.assertEqual(git(d, "log", "-1", "--format=%s"), "數字改成 12")                  # the round is a commit of the app's own repository
                self.assertEqual(git(d, "status", "--porcelain"), "")
                self.assertEqual(git(ws / "neighbour", "rev-parse", "HEAD"), neighbour)             # nothing else was touched
                self.assertFalse((ws / ".git").exists())

                async with ProdEnv(repo=ws) as prod:
                    await prod.add_node("e1", EPAPER)
                    r = await prod.deploy(APP, ["e1"])
                    self.assertTrue(r["ok"], r)
                    self.assertEqual((r["deployment"]["state"], r["deployment"]["version"]), ("running", v1))
                    blank = len(set((await prod.shot("e1"))["pixels"]))
                    self.assertGreater(blank, 1)                                                     # the screen read back is not blank

                    venv.script(round_script(34), app=APP)
                    await venv.engine.say(APP, "數字改成 34")
                    self.assertEqual(await venv.wait_idle(APP), "idle")
                    v2 = git(d, "rev-parse", "HEAD")
                    self.assertNotEqual(v2, v1)
                    self.assertEqual(git(d, "rev-list", "--count", "HEAD"), "3")
                    before = (await prod.shot("e1"))["sha256"]
                    r = await prod.deploy(APP, ["e1"])                                                # no version given: the repository's latest commit
                    self.assertTrue(r["ok"], r)
                    self.assertEqual(r["deployment"]["version"], v2)
                    self.assertNotEqual((await prod.shot("e1"))["sha256"], before)                   # the new version's picture
                    rows = await prod.call("versions", app=APP)
                    self.assertEqual([v["version"] for v in rows["versions"]][:3], [v2, v1, first])

                    r = await prod.call("rollback", app=APP)                                          # rollback is per app: back to the first version
                    self.assertTrue(r["ok"], r)
                    self.assertEqual(r["deployment"]["version"], v1)
        asyncio.run(asyncio.wait_for(go(), 150))


if __name__ == "__main__":
    unittest.main()
