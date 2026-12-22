"""Which platform is this (hub/platformid.py): `weave --version`, `weave doctor`, hub.json, the Hub's trace and the workbench say the same thing; "unknown" when git cannot tell."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import contract
from cli import main
from hub import platformid
from hub.hub import Hub
from hub.trace import Trace


def git(d, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", "-C", str(d), *who, *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-ver-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root, self.sdk = self.dir / "platform", self.dir / "platform" / "deps" / "edgeweave-sdk"
        self.sdk.mkdir(parents=True)

    def repos(self):
        for d, f in ((self.sdk, "s"), (self.root, "p")):
            git(d, "init", "-q")
            (d / f).write_text("1")
            git(d, "add", "-A")                                      # the SDK's repository inside becomes a pinned commit, as a submodule does
            git(d, "commit", "-qm", "one")

    def test_a_clean_checkout_and_a_changed_one(self):
        self.repos()
        head, sdk = git(self.root, "rev-parse", "HEAD"), git(self.sdk, "rev-parse", "HEAD")
        p = platformid.read(self.root, self.sdk)
        self.assertEqual((p["commit"], p["dirty"], p["sdk"], p["sdk_checkout"]), (head, False, sdk, None))
        self.assertTrue(head.startswith(p["describe"]))
        self.assertEqual(p["contract_version"], contract.load()["version"])
        (self.root / "p").write_text("2")
        p = platformid.read(self.root, self.sdk)
        self.assertEqual((p["dirty"], p["describe"].endswith("-dirty")), (True, True))

    def test_an_sdk_that_is_not_the_pinned_one_is_named(self):
        self.repos()
        pin = git(self.sdk, "rev-parse", "HEAD")
        (self.sdk / "s").write_text("2")
        git(self.sdk, "commit", "-qam", "two")
        p = platformid.read(self.root, self.sdk)
        self.assertEqual((p["sdk"], p["sdk_checkout"], p["dirty"]), (pin, git(self.sdk, "rev-parse", "HEAD"), True))

    def test_without_a_repository_or_without_git_it_is_unknown(self):
        self.assertEqual({k: v for k, v in platformid.read(self.root, self.sdk).items() if k != "contract_version"},
                         {"describe": "unknown", "commit": "unknown", "dirty": None, "sdk": "unknown", "sdk_checkout": None})
        self.repos()
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            self.assertEqual(platformid.read(self.root, self.sdk)["describe"], "unknown")

    def test_a_folder_inside_another_repository_does_not_borrow_its_commit(self):
        git(self.dir, "init", "-q")
        git(self.dir, "commit", "-qm", "outer", "--allow-empty")
        self.assertEqual(platformid.read(self.root, self.sdk)["commit"], "unknown")


class ShownTests(unittest.TestCase):
    def weave(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en"}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                return main.main(list(args)), out.getvalue(), err.getvalue()
            except SystemExit as e:
                return e.code, out.getvalue(), err.getvalue()

    def test_the_command(self):
        code, out, _ = self.weave("--version")
        p = platformid.identity()
        self.assertEqual(code, 0)
        self.assertIn("EdgeWeave " + p["describe"], out)
        self.assertIn("contract_version %d" % contract.load()["version"], out)
        code, out, _ = self.weave("--json", "--version")
        self.assertEqual((code, json.loads(out)), (0, p))

    def test_no_command_is_still_bad_usage(self):
        code, _, err = self.weave()
        self.assertEqual(code, 2)
        self.assertIn("required: cmd", err)

    def test_doctor_and_the_hub_and_the_workbench_say_the_same(self):
        from cli import doctor
        from workbench.core import Workbench
        p = platformid.identity()
        self.assertTrue(any(p["describe"] in text for _, _, text, _ in doctor.checks()))

        async def go():
            trace = Trace()
            hub = Hub("t", trace=trace)
            await hub.start()
            await hub.stop()
            return hub.platform, [e for e in trace.events if e["ev"] == "hub_listen"][0]["platform"]
        self.assertEqual(asyncio.run(go()), (p, p))
        older = dict(p, describe="older")
        wb = Workbench({"host": "127.0.0.1", "port": 1, "token": "t", "platform": older}, [])
        self.assertEqual(wb.state_payload()["platform"], {"workbench": p, "hub": older})

    def test_git_is_asked_once_per_process(self):
        platformid.identity()
        with mock.patch.object(platformid.subprocess, "run", side_effect=AssertionError("asked again")):
            platformid.identity()


if __name__ == "__main__":
    unittest.main()
