"""端到端：App 範本、bin/weave 各指令（含多行程的 hub／pool／shot，裝置是另一個行程的假節點）。"""
import asyncio
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

import contract
from cli import hubfile, scaffold
from tests.support import ROOT, build, with_vibe_agent
from tests.paths import TEST_BOARDS  # noqa: E402

WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]


def descendants(pid):
    """pid 的所有子孫行程（讀 /proc，只看這個行程樹；別人在這台機器上跑的 weave-rt 不會被算進來）。"""
    kids = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
            ppid = int(stat[stat.rindex(")") + 2:].split()[1])
        except (OSError, ValueError):
            continue
        kids.setdefault(ppid, []).append(int(d.name))
    out, todo = [], [pid]
    while todo:
        for k in kids.get(todo.pop(), []):
            out.append(k)
            todo.append(k)
    return out


def cmdline(pid):
    try:
        return Path("/proc/%d/cmdline" % pid).read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class ScaffoldTests(unittest.TestCase):
    def test_create_refuse_overwrite_dry_run(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            dpath, files = scaffold.create("hello", dry_run=True, base=d)
            self.assertFalse(dpath.exists())
            dpath, files = scaffold.create("hello", base=d)
            self.assertEqual(files, [".gitignore", "app.toml", "main.lua"])
            self.assertTrue((dpath / ".git").is_dir())
            before = (dpath / "main.lua").read_text()
            with self.assertRaises(ValueError):
                scaffold.create("hello", base=d)
            self.assertEqual((dpath / "main.lua").read_text(), before)
            for bad in ("", "Hello", "1abc", "a b", "../x", "x" * 40):
                with self.assertRaises(ValueError):
                    scaffold.create(bad, base=d)

class CliTests(unittest.TestCase):
    def sh(self, *args, timeout=60, env=None, **kw):
        env = {**(os.environ if env is None else env), "EDGEWEAVE_LANG": "en"}          # the command line speaks the language of the environment: pin English
        return subprocess.run(WEAVE + list(args), capture_output=True, text=True, timeout=timeout, cwd=ROOT, env=env, **kw)

    def test_doctor_json(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            r = self.sh("doctor", "--json", env=with_vibe_agent(d))
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"], data)
        names = {c["name"] for c in data["checks"]}
        self.assertTrue({"Python", "Pillow", "gcc", "Chinese font", "Lua source"} <= names)

    def test_app_new_cli(self):
        """Apps are created in the workspace (a plain folder; the app is a git repository of its own), never in the platform repository."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            env = {**os.environ, "EDGEWEAVE_WORKSPACE": str(Path(d) / "ws")}
            r = self.sh("app", "new", "zz-dry", "--dry-run", "--json", env=env)
            self.assertEqual(r.returncode, 0)
            self.assertFalse((Path(d) / "ws").exists())                     # a dry run writes nothing
            self.assertFalse((ROOT / "apps").exists())
            r = self.sh("app", "new", "hello", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((Path(d) / "ws" / "hello" / "main.lua").is_file())
            self.assertTrue((Path(d) / "ws" / "hello" / ".git").exists())
            self.assertFalse((Path(d) / "ws" / ".git").exists())
            self.assertFalse((ROOT / "apps").exists())
            r = self.sh("app", "new", "hello", env=env)
            self.assertEqual(r.returncode, 2)
            self.assertIn("is not overwritten", r.stderr)

    def test_app_test_cli_runs_the_apps_own_tests_with_the_platform_import_path(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            env = {**os.environ, "EDGEWEAVE_WORKSPACE": str(Path(d) / "ws")}
            self.assertEqual(self.sh("app", "new", "hello", env=env).returncode, 0)
            r = self.sh("app", "test", "hello", env=env)
            self.assertEqual(r.returncode, 2)                                  # no tests/ yet
            self.assertIn("tests/", r.stderr + r.stdout)
            t = Path(d) / "ws" / "hello" / "tests"
            t.mkdir()
            (t / "support.py").write_text("VALUE = 7\n")
            (t / "test_it.py").write_text(
                "import os, unittest\nfrom pathlib import Path\n\nfrom tests.support import ROOT as PLATFORM_TESTS_ROOT\nfrom .support import VALUE\n\n\nclass T(unittest.TestCase):\n"
                "    def test_platform_import_and_root(self):\n"
                "        import contract, tests.fake_device\n"
                "        self.assertEqual(Path(os.environ['EDGEWEAVE_ROOT']), Path(tests.fake_device.__file__).resolve().parent.parent.parent)\n"
                "        self.assertEqual(PLATFORM_TESTS_ROOT, Path(os.environ['EDGEWEAVE_ROOT']))      # `tests` is the platform's, not the app's\n"
                "        self.assertEqual(VALUE, 7)                                                     # the app's own support, by relative import\n"
                "        self.assertEqual(Path(os.environ['EDGEWEAVE_APP_DIR']), Path.cwd())\n"
                "        self.assertTrue((Path.cwd() / 'app.toml').is_file())\n\n\n"
                "    def test_fails_on_purpose(self):\n        self.assertEqual(os.environ.get('FAIL_ME'), None)\n")
            self.assertEqual(self.sh("app", "test", "hello", env=env).returncode, 0)
            r = self.sh("app", "test", "hello", env={**env, "FAIL_ME": "1"})
            self.assertEqual(r.returncode, 1)                                  # the app's own failures come back as a failing exit code
            self.assertIn("test_fails_on_purpose", r.stdout)
            r = self.sh("app", "test", "hello", "-k", "platform_import", env={**env, "FAIL_ME": "1"})
            self.assertEqual(r.returncode, 0, r.stdout)                        # arguments after the app go to unittest
            self.assertEqual(self.sh("app", "test", "nope", env=env).returncode, 2)

    def test_usage_errors(self):
        r = self.sh("shot", "nobody", "--hub-file", "/var/tmp/definitely-not-here.json")
        self.assertEqual(r.returncode, 1)
        # A named file is never replaced by another Hub: the error says so instead of "No Hub is running".
        self.assertIn("never another Hub", r.stderr)

    def test_hub_devices_pool_and_shot_as_separate_processes(self):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            hf = str(Path(d) / "hub.json")
            tr = str(Path(d) / "trace.jsonl")
            procs = []
            rt_pids = []

            def inject(node, cap, value):
                """Somebody uses the device: what the device itself would report."""
                async def go():
                    c = await hubfile.tool_client(hubfile.read(hf))
                    try:
                        return await c.rpc(c.find_node(node)["node_id"], "sim", "inject", {"cap": cap, "value": value})
                    finally:
                        await c.close()
                return asyncio.run(go())

            def spawn(*args):
                p = subprocess.Popen(WEAVE + ["--hub-file", hf] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, cwd=ROOT, start_new_session=True)
                procs.append(p)
                return p
            try:
                hub = spawn("app", "run", "examples/comfort", "--trace", tr)
                end = time.time() + 10
                while not Path(hf).exists() and time.time() < end:
                    time.sleep(0.05)
                self.assertTrue(Path(hf).exists())
                self.assertEqual(oct(Path(hf).stat().st_mode & 0o777), "0o600")
                info = json.loads(Path(hf).read_text())
                self.assertEqual(info["host"], "127.0.0.1")
                for board, name in (("waveshare-esp32-s3-epaper-1.54g", "epaper"), ("waveshare-esp32-c6-touch-lcd-1.83", "c6"),
                                    ("host-services", "host")):
                    procs.append(subprocess.Popen([WEAVE[0], "-m", "tests.device_process", hf, board, name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                  text=True, cwd=ROOT, start_new_session=True))
                end = time.time() + 15
                while time.time() < end:
                    p = self.sh("pool", "--json", "--hub-file", hf)
                    if p.returncode == 0 and len(json.loads(p.stdout)["directory"]["nodes"]) == 3:
                        break
                    time.sleep(0.2)
                self.assertEqual(len(json.loads(p.stdout)["directory"]["nodes"]), 3, p.stdout + p.stderr)
                self.assertIn("epaper", self.sh("pool", "--hub-file", hf).stdout)
                inject("epaper", "temp", 26.5)
                inject("epaper", "humidity", 40)
                time.sleep(1.0)       # app 在節點到齊後 0.6 秒才啟動
                for _ in range(40):
                    if '"app_start"' in Path(tr).read_text():
                        break
                    time.sleep(0.25)
                time.sleep(0.5)
                inject("epaper", "temp", 26.5)
                time.sleep(0.5)
                s1 = json.loads(self.sh("shot", "c6", "-o", str(Path(d) / "c6.png"), "--json", "--hub-file", hf).stdout)
                self.assertTrue(s1["ok"] and s1["sha256_verified"])
                self.assertEqual(s1["boot_id"], s1["directory_boot_id"])
                self.assertEqual((s1["width"], s1["height"]), (240, 284))
                inject("c6", "boot", "click")
                time.sleep(0.6)
                s2 = json.loads(self.sh("shot", "c6", "-o", str(Path(d) / "c6b.png"), "--json", "--hub-file", hf).stdout)
                self.assertNotEqual(s1["sha256"], s2["sha256"])
                self.assertEqual(s1["boot_id"], s2["boot_id"])
                # 只算這個 Hub 自己的子孫行程；這台機器上別處（例如另一個工作目錄的 weave ui）的 weave-rt 與此無關
                rt_pids = [p for p in descendants(hub.pid) if "weave-rt" in cmdline(p) and "comfort/main.lua" in cmdline(p)]
                self.assertTrue(rt_pids)
            finally:
                if hub.poll() is None:
                    os.kill(hub.pid, signal.SIGTERM)       # 先只收 Hub：它要負責收掉自己的 app 行程
                try:
                    hub.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(hub.pid, signal.SIGKILL)
                after_hub = [pid for pid in rt_pids if pid_alive(pid)] if rt_pids else []
                for p in procs:
                    if p.poll() is None:
                        os.killpg(p.pid, signal.SIGTERM)
                for p in procs:
                    try:
                        p.wait(8)
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid, signal.SIGKILL)
                    p.stdout.close()
            self.assertFalse(Path(hf).exists(), "Hub 結束時要刪掉連線資訊檔")
            self.assertEqual(after_hub, [], "Hub 結束時 app 行程沒有被收掉")


if __name__ == "__main__":
    unittest.main()
