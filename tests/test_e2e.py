"""端到端：demo 劇本、第三塊板子、拿掉 raster.text、bin/weave 各指令（含多行程的 hub／sim／pool／press／shot）。"""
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
from cli import demo, scaffold
from tests.support import ROOT, build
from tests.paths import TEST_BOARDS  # noqa: E402

WEAVE = [sys.executable if False else "/usr/bin/python3", str(ROOT / "bin" / "weave")]
THIRD = '''id = "sim-mono-128x64"
chip = "none"
source = "測試用的虛構板"
[[capability]]
id = "screen"
kind = "display.scene"
  [capability.spec]
  width = 128
  height = 64
  palette = ["white", "black"]
  font_tiers = ["small", "medium", "large"]
  max_elements = 20
  max_mask_bytes = 1024
  refresh = "fast"
  sleepy = false
'''


def run_demo(out, **kw):
    build("build/libweave_scene.so")
    build("build/weave-rt")
    return asyncio.run(asyncio.wait_for(demo.run(out, **kw), 45))


def rgb_set(path):
    with Image.open(path) as f:
        im = f.convert("RGB")
    return im.size, {c for _, c in im.getcolors(1 << 20)}


def hexrgb(name):
    h = contract.load()["colors"][name]
    return (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16))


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


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(dir="/var/tmp")
        cls.out = Path(cls.tmp.name) / "a"
        cls.res = run_demo(cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_ok_and_files(self):
        self.assertTrue(self.res["ok"], self.res["problems"])
        self.assertTrue((self.out / "epaper.png").exists() and (self.out / "c6.png").exists())
        self.assertTrue((self.out / "trace.jsonl").exists())
        self.assertFalse(self.res["leftover_process"])
        self.assertLess(self.res["seconds"], 10)

    def test_png_sizes_and_palettes(self):
        size, colors = rgb_set(self.out / "epaper.png")
        self.assertEqual(size, (200, 200))
        allowed = {hexrgb(c) for c in ("white", "black", "red", "yellow")}
        self.assertTrue(colors <= allowed, colors)
        self.assertGreaterEqual(len(colors), 3)                # 白、黑、紅都在
        size, colors = rgb_set(self.out / "c6.png")
        self.assertEqual(size, (240, 284))
        allowed = {hexrgb(c) for c in contract.load()["colors"]}
        self.assertTrue(colors <= allowed)

    def test_both_screens_changed_page_and_identity_evidence(self):
        for name in ("epaper", "c6"):
            s = self.res["screens"][name]
            self.assertTrue(s["page_changed"])
            self.assertNotEqual(s["sha256"], s["sha256_page1"])
            self.assertRegex(s["node_id"], r"^0x[0-9a-f]{16}$")
            self.assertRegex(s["boot_id"], r"^[0-9a-f]{16}$")
            self.assertEqual(s["rejected"], [])
            self.assertIn("23.5", " ".join(s["texts"]))
            self.assertIn("61.0", " ".join(s["texts"]))

    def test_trace_covers_every_kind_of_event_with_node_id(self):
        events = [json.loads(l) for l in (self.out / "trace.jsonl").read_text().splitlines()]
        kinds = {e["ev"] for e in events}
        for want in ("link_up", "manifest", "directory", "bind", "subscribe", "publish", "deliver", "rpc_request",
                     "rpc_reply", "perm", "app_start", "app_exit"):
            self.assertIn(want, kinds)
        for e in events:
            self.assertRegex(e["node_id"], r"^0x[0-9a-f]{16}$")
        self.assertEqual([e["n"] for e in events], list(range(1, len(events) + 1)))
        shows = [e for e in events if e["ev"] == "rpc_reply" and e.get("method") == "show"]
        self.assertTrue(shows and all(e["result"]["ok"] for e in shows))          # 驗證結果在 trace 裡
        self.assertNotIn("token", json.dumps(events))
        self.assertTrue(any(e["ev"] == "manifest" and e["boot_id"] for e in events))

    def test_deterministic_pixels_across_runs(self):
        out2 = Path(self.tmp.name) / "b"
        r2 = run_demo(out2)
        for name in ("epaper", "c6"):
            self.assertEqual(self.res["screens"][name]["sha256"], r2["screens"][name]["sha256"])
            self.assertEqual((self.out / (name + ".png")).read_bytes(), (out2 / (name + ".png")).read_bytes())
            # 但開機編號每次都不同
            self.assertNotEqual(self.res["screens"][name]["boot_id"], r2["screens"][name]["boot_id"])

    def test_app_source_names_no_board_and_no_screen_size(self):
        src = (ROOT / "examples" / "comfort" / "main.lua").read_text(encoding="utf-8") + \
              (ROOT / "examples" / "comfort" / "app.toml").read_text(encoding="utf-8")
        for b in (TEST_BOARDS).glob("*.toml"):
            board_id = re.search(r'^id\s*=\s*"([^"]+)"', b.read_text(), re.M).group(1)
            self.assertNotIn(board_id, src)
        for word in ("waveshare", "epaper", "e-paper", "c6", "esp32", "lcd"):
            self.assertNotIn(word, src.lower().replace("e-paper", ""), word)
        for num in ("200", "240", "284", "128", "64"):
            self.assertIsNone(re.search(r"\b%s\b" % num, src), num)

    def test_no_port_left_open(self):
        port = int(next(json.loads(l)["port"] for l in (self.out / "trace.jsonl").read_text().splitlines()
                        if json.loads(l)["ev"] == "hub_listen"))
        s = socket.socket()
        s.settimeout(1)
        self.assertNotEqual(s.connect_ex(("127.0.0.1", port)), 0)
        s.close()


class ExperimentTests(unittest.TestCase):
    def test_third_board_needs_only_a_board_file(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            b = Path(d) / "third.toml"
            b.write_text(THIRD)
            res = run_demo(Path(d) / "out", extra_boards=[str(b)])
            self.assertTrue(res["ok"], res["problems"])
            s = res["screens"]["sim-mono-128x64"]
            self.assertEqual((s["width"], s["height"]), (128, 64))
            self.assertEqual(s["rejected"], [])
            self.assertTrue(s["page_changed"])
            self.assertTrue(set(s["colors"]) <= {"white", "black"})
            self.assertEqual(rgb_set(Path(s["png"]))[0], (128, 64))

    def test_board_too_small_is_rejected_loudly_not_silently(self):
        tiny = THIRD.replace("width = 128", "width = 30").replace("height = 64", "height = 20")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            b = Path(d) / "tiny.toml"
            b.write_text(tiny)
            res = run_demo(Path(d) / "out", extra_boards=[str(b)])
            self.assertTrue(res["ok"], res["problems"])               # 標準兩塊不受影響
            s = res["screens"]["sim-mono-128x64"]
            self.assertTrue(s["rejected"])
            self.assertIn("元素 #", s["rejected"][0])
            trace = [json.loads(l) for l in (Path(d) / "out" / "trace.jsonl").read_text().splitlines()]
            rej = [e for e in trace if e["ev"] == "rpc_reply" and e.get("target") == "sim-mono-128x64" and e.get("method") == "show" and not e["result"]["ok"]]
            self.assertTrue(rej)
            self.assertRegex(rej[0]["result"]["error"], r"元素 #\d+：\w+")

    def test_without_raster_text_falls_back_to_english(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            with_ = run_demo(Path(d) / "a")
            without = run_demo(Path(d) / "b", with_host=False)
            self.assertTrue(without["ok"], without["problems"])
            self.assertEqual(without["nodes"], ["epaper", "c6"])
            for name in ("epaper", "c6"):
                self.assertIn("Indoor", without["screens"][name]["texts"])
                self.assertIn("Humidity", without["screens"][name]["texts"])
                self.assertNotIn("Indoor", with_["screens"][name]["texts"])        # 有 raster.text 時用遮罩
                self.assertNotEqual(with_["screens"][name]["sha256"], without["screens"][name]["sha256"])
            trace = (Path(d) / "b" / "trace.jsonl").read_text()
            self.assertNotIn('"raster.text"', trace.split('"ev": "bind"')[0])
            bind = [json.loads(l) for l in trace.splitlines() if '"need": "text"' in l][0]
            self.assertEqual(bind["bound"], [])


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

    def test_scaffolded_app_runs_on_every_board(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            app_dir, _ = scaffold.create("hello", base=d)
            res = run_demo(Path(d) / "out", app_dir=app_dir)
            # 範本 app 不處理按鈕，所以「按鈕後換頁」這類劇本檢查會報問題；但畫面要都畫出來、沒有被拒絕
            for name in ("epaper", "c6"):
                self.assertEqual(res["screens"][name]["rejected"], [])
                self.assertIn("hello", res["screens"][name]["texts"])


class CliTests(unittest.TestCase):
    def sh(self, *args, timeout=60, env=None, **kw):
        env = {**(os.environ if env is None else env), "EDGEWEAVE_LANG": "en"}          # the command line speaks the language of the environment: pin English
        return subprocess.run(WEAVE + list(args), capture_output=True, text=True, timeout=timeout, cwd=ROOT, env=env, **kw)

    def test_demo_json_and_short_default_output(self):
        r = self.sh("demo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(len(r.stdout.splitlines()), 12)                         # 預設只印摘要
        log = re.search(r"Full output: (\S+)", r.stdout).group(1)
        self.assertTrue((ROOT / log).exists())
        self.assertGreater(len((ROOT / log).read_text().splitlines()), 3)
        r = self.sh("demo", "--json")
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["screens"]["epaper"]["png"].split("/")[-1], "epaper.png")
        self.assertTrue((ROOT / "out" / "epaper.png").exists() and (ROOT / "out" / "c6.png").exists())

    def test_doctor_json(self):
        r = self.sh("doctor", "--json")
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"], data)
        names = {c["name"] for c in data["checks"]}
        self.assertTrue({"Python", "Pillow", "gcc", "Chinese font", "Lua source"} <= names)

    def test_mock_accept_and_reject(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            ok = Path(d) / "ok.json"
            ok.write_text(json.dumps({"background": "white", "elements": [
                {"kind": "rect", "x": 0, "y": 0, "w": 50, "h": 20, "color": "red", "filled": True}]}))
            bad = Path(d) / "bad.json"
            bad.write_text(json.dumps({"background": "white", "elements": [
                {"kind": "rect", "x": 0, "y": 0, "w": 5, "h": 5, "color": "black"},
                {"kind": "rect", "x": 190, "y": 0, "w": 50, "h": 20, "color": "red"}]}))
            out = Path(d) / "o.png"
            r = self.sh("mock", "waveshare-esp32-s3-epaper-1.54g", str(ok), "-o", str(out))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(rgb_set(out)[0], (200, 200))
            r = self.sh("mock", "waveshare-esp32-s3-epaper-1.54g", str(bad), "-o", str(Path(d) / "x.png"), "--json")
            self.assertEqual(r.returncode, 1)
            j = json.loads(r.stdout)
            self.assertEqual((j["rejected"]["element"], j["rejected"]["rule"]), (1, "out_of_bounds"))
            self.assertFalse((Path(d) / "x.png").exists())
            # 同一份場景在較寬的 C6 上通過
            r = self.sh("mock", "waveshare-esp32-c6-touch-lcd-1.83", str(bad), "-o", str(Path(d) / "c.png"))
            self.assertEqual(r.returncode, 0, r.stdout)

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
                "        import contract, sim.node\n"
                "        self.assertEqual(Path(os.environ['EDGEWEAVE_ROOT']), Path(sim.node.__file__).resolve().parent.parent)\n"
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
        self.assertIn("No Hub is running", r.stderr)

    def test_hub_sim_pool_press_set_shot_as_separate_processes(self):
        build("build/libweave_scene.so")
        build("build/weave-rt")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            hf = str(Path(d) / "hub.json")
            tr = str(Path(d) / "trace.jsonl")
            procs = []
            rt_pids = []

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
                    spawn("sim", board, "--name", name)
                end = time.time() + 15
                while time.time() < end:
                    p = self.sh("pool", "--json", "--hub-file", hf)
                    if p.returncode == 0 and len(json.loads(p.stdout)["directory"]["nodes"]) == 3:
                        break
                    time.sleep(0.2)
                self.assertEqual(len(json.loads(p.stdout)["directory"]["nodes"]), 3, p.stdout + p.stderr)
                self.assertIn("epaper", self.sh("pool", "--hub-file", hf).stdout)
                self.assertEqual(self.sh("set", "epaper", "temp", "26.5", "--hub-file", hf).returncode, 0)
                self.assertEqual(self.sh("set", "epaper", "humidity", "40", "--hub-file", hf).returncode, 0)
                r = self.sh("set", "epaper", "screen", "1", "--hub-file", hf)
                self.assertEqual(r.returncode, 1)
                time.sleep(1.0)       # app 在節點到齊後 0.6 秒才啟動
                for _ in range(40):
                    if '"app_start"' in Path(tr).read_text():
                        break
                    time.sleep(0.25)
                time.sleep(0.5)
                self.assertEqual(self.sh("set", "epaper", "temp", "26.5", "--hub-file", hf).returncode, 0)
                time.sleep(0.5)
                s1 = json.loads(self.sh("shot", "c6", "-o", str(Path(d) / "c6.png"), "--json", "--hub-file", hf).stdout)
                self.assertTrue(s1["ok"] and s1["sha256_verified"])
                self.assertEqual(s1["boot_id"], s1["directory_boot_id"])
                self.assertEqual((s1["width"], s1["height"]), (240, 284))
                r = self.sh("press", "c6", "boot", "--hub-file", hf)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                time.sleep(0.6)
                s2 = json.loads(self.sh("shot", "c6", "-o", str(Path(d) / "c6b.png"), "--json", "--hub-file", hf).stdout)
                self.assertNotEqual(s1["sha256"], s2["sha256"])
                self.assertEqual(s1["boot_id"], s2["boot_id"])
                self.assertEqual(self.sh("press", "c6", "nope", "--hub-file", hf).returncode, 1)
                self.assertEqual(self.sh("press", "ghost", "boot", "--hub-file", hf).returncode, 1)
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
