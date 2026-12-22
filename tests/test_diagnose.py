"""weave device diagnose: a read-only bundle with a one-sentence conclusion first; from stored data when the device is away, with its log and screen when it is connected; bounded; without secrets."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cli import diagnose, hubfile, main, redact
from hub import debuglog, triallog
from hub.client import Client
from hub.hub import Hub
from tests.test_timeline import checkin

NODE = "panel-1"
NOW = time.mktime((2026, 11, 20, 12, 0, 0, 0, 0, -1))
WIFI, TOKEN, KEY, ENVPASS = "wifi-Pa55-fake", "hub-token-fake-0123", "ab" * 32, "ha-fake-longlived"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-diag-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state, self.secrets = self.tmp / "state", self.tmp / "secrets"
        (self.state / "logs").mkdir(parents=True)
        self.secrets.mkdir()
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en"})
        p.start()
        self.addCleanup(p.stop)

    def trace(self, start, events):
        name = "trace-%s.jsonl" % time.strftime("%Y%m%d-%H%M%S", time.localtime(start))
        with open(self.state / "logs" / name, "w") as f:
            for n, (at, ev, fields) in enumerate([(start, "hub_listen", {})] + sorted(events, key=lambda x: x[0]) + [(NOW, "hub_stop", {})], 1):
                f.write(json.dumps({"n": n, "t": round(at - start, 3), "ev": ev, "node_id": "0x00", **fields}) + "\n")

    def state_json(self, **kw):
        (self.state / "state.json").write_text(json.dumps({"nodes": {NODE: {"label": "Kitchen", "board": "board-x"}}, **kw}))

    def node_file(self, name, text):
        p = self.state / "nodes" / NODE / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def collect(self, ref=NODE, **kw):
        kw.setdefault("now", NOW)
        r = diagnose.collect(self.state, self.state / "hub.json", ref, kw.pop("since", kw["now"] - 6 * 3600), secrets_dir=self.secrets, **kw)
        r["text"] = {f: (Path(r["dir"]) / f).read_text() for f in r["files"] if not f.endswith(".png")}
        return r


class OfflineTests(Case):
    def quiet(self):
        """A device that checks in every five minutes until shortly before now."""
        t0 = NOW - 3 * 3600
        return t0 - 60, [e for i in range(36) for e in checkin(t0 + i * 300, node=NODE, reset="power_on", boot=5)]

    def test_a_healthy_device(self):
        start, ev = self.quiet()
        self.trace(start, ev)
        self.state_json()
        r = self.collect()
        self.assertEqual(r["rule"], "nothing_found")
        self.assertEqual(r["text"]["summary.md"].splitlines()[0], r["conclusion"])
        self.assertIn("Nothing wrong was found with panel-1", r["conclusion"])
        self.assertTrue(r["dir"].startswith(str(self.state / "nodes" / NODE / "diagnose")) and r["dir"].endswith("-manual"))
        self.assertEqual(stat.S_IMODE(Path(r["dir"]).stat().st_mode), 0o700)
        self.assertEqual({stat.S_IMODE((Path(r["dir"]) / f).stat().st_mode) for f in r["files"]}, {0o600})
        self.assertIn("crash.json", [m["what"] for m in r["missing"]])                  # what is not there is said, with the reason
        self.assertIn("What only the connected device can tell", r["text"]["summary.md"])

    def test_the_name_shown_to_people_finds_it_and_a_second_run_gets_its_own_folder(self):
        start, ev = self.quiet()
        self.trace(start, ev)
        self.state_json()
        a, b = self.collect("kitchen"), self.collect()
        self.assertEqual((a["node"], b["node"]), (NODE, NODE))
        self.assertNotEqual(a["dir"], b["dir"])

    def test_the_gravest_finding_is_the_conclusion(self):
        t0 = NOW - 3600
        deny = {"subject": "app:clock@" + NODE, "category": "network", "cap": "net.http", "action": "get", "target": "hub", "mode": "ask", "decision": "deny"}
        fail = {"caller": "app:wall", "target": NODE, "cap": "screen", "method": "show", "rpc": 1, "status": "failed", "error": "bad_args: args.scene：too big"}
        base = checkin(t0, node=NODE, reset="power_on", boot=5)
        self.state_json(device_apps={NODE: {"approved": {"clock": ["net"]}}})
        self.trace(t0 - 60, base + [(t0 + 60, "rpc_request", fail), (t0 + 61, "rpc_request", fail)])
        r = self.collect()
        self.assertEqual(r["rule"], "errors")
        self.assertIn("(2 times): app:wall → panel-1 screen.show: bad_args: args.scene", r["conclusion"])
        self.trace(t0 - 60, base + [(t0 + 60, "rpc_request", fail), (t0 + 61, "rpc_request", fail), (t0 + 62, "perm", deny),
                                    (t0 + 50, "app_bound", {"node": NODE, "app": "clock", "perms": {"net": "ask"}})])
        r = self.collect()
        self.assertEqual(r["rule"], "permission_denied")
        self.assertIn("clock: approved at install: net; the device's answers when it last bound the app: net=ask; refused in this period: net=1", r["text"]["summary.md"])
        self.assertIn("net was approved at install but refused now", r["text"]["summary.md"])
        self.trace(t0 - 60, base + [(t0 + 62, "perm", deny)] + checkin(t0 + 600, node=NODE, reset="panic", boot=6))
        self.node_file("resets.jsonl", json.dumps({"key": "boot-6/e1", "at": t0 + 600, "node": NODE, "reset": "panic", "boot": 6, "log": [], "panic": ["W (1) lastpanic: task=ui cause=IllegalInstruction pc=0x42"]}) + "\n")
        r = self.collect()
        self.assertEqual(r["rule"], "abnormal_reboot")
        self.assertEqual(json.loads(r["text"]["crash.json"])["key"], "boot-6/e1")

    def test_a_device_that_went_silent_and_one_that_was_not_there_at_all(self):
        self.trace(NOW - 5 * 3600, [e for i in range(5) for e in checkin(NOW - 4 * 3600 + i * 300, node=NODE)])
        self.state_json()
        self.assertEqual(self.collect()["rule"], "silent")
        r = self.collect(since=NOW - 600)
        self.assertEqual(r["rule"], "not_seen")

    def test_stored_logs_and_operations_are_in_it(self):
        start, ev = self.quiet()
        self.trace(start, ev)
        self.state_json()
        for mod, kind, key in ((triallog, "trials", "trial-1"), (debuglog, "debug", "debug-0000002a-boot5")):
            self.node_file(mod.index_path(self.state, NODE).name, json.dumps({"key": key, "at": NOW - 60, "lines": 1}) + "\n")
            p = mod.log_path(self.state, NODE, key)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("I (1) %s line\n" % kind)
        self.node_file("ops.jsonl", json.dumps({"at": NOW - 50, "from": "cli", "cap": "sys.firmware", "method": "restart", "args": {"names": [], "shown": {}}, "ok": True, "error": None}) + "\n")
        r = self.collect()
        self.assertIn("trials line", r["text"]["trial-trial-1.log"])
        self.assertIn("debug line", r["text"]["debug-debug-0000002a-boot5.log"])
        self.assertIn("sys.firmware.restart()  done", r["text"]["summary.md"])

    def test_no_known_secret_is_in_any_file(self):
        start, ev = self.quiet()
        t = NOW - 1000
        call = {"name": "cli-1", "caller": "cli-1", "target": NODE, "cap": "wifi", "method": "join", "rpc": 1, "hub_rpc": 9}
        self.trace(start, ev + [
            (t, "rpc_request", {**call, "status": "forwarded", "args": {"ssid": "HomeNet-fake", "password": WIFI}}),
            (t + 1, "rpc_reply", {**call, "name": None, "ok": False, "result": None, "error": "cannot join with " + WIFI}),
            (t + 2, "app_error", {"name": NODE, "app": "x", "where": "start", "msg": "Authorization: Bearer abcdefgh12345678 and api_key=zzTopSecret and http://bob:hunter22@host/ and " + ENVPASS})])
        self.state_json(deployments={"x": {"targets": [NODE], "settings": {"api_token": "settings-token-fake"}}})
        (self.state / "pairing.json").write_text(json.dumps({NODE: KEY}))
        (self.state / "hub.json").write_text(json.dumps({"host": "127.0.0.1", "port": 1, "token": TOKEN, "pid": os.getpid()}))
        (self.secrets / "ha.env").write_text("HA_TOKEN=%s\nHA_URL=http://ha.example\n" % ENVPASS)
        self.node_file("debug.jsonl", json.dumps({"key": "debug-1", "at": NOW - 60}) + "\n")
        p = debuglog.log_path(self.state, NODE, "debug-1")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("wifi password was %s, key %s, hub %s, app settings-token-fake\n" % (WIFI, KEY.upper(), TOKEN))
        self.node_file("ops.jsonl", json.dumps({"at": NOW - 50, "from": "cli", "cap": "x", "method": "y", "args": {}, "ok": False, "error": "said " + WIFI}) + "\n")
        r = self.collect()
        everything = "\n".join(p.read_text() for p in Path(r["dir"]).iterdir()) + json.dumps({k: v for k, v in r.items() if k != "text"})
        for secret in (WIFI, TOKEN, KEY, KEY.upper(), ENVPASS, "HomeNet-fake", "settings-token-fake", "abcdefgh12345678", "zzTopSecret", "hunter22"):
            self.assertNotIn(secret, everything)
        self.assertIn(redact.MARK, everything)
        self.assertIn('"names": ["password", "ssid"]', r["text"]["trace.jsonl"])          # that it happened stays visible

    def test_the_trace_slice_is_bounded_and_keeps_the_newest(self):
        start, ev = self.quiet()
        self.trace(start, ev)
        self.state_json()
        with mock.patch.object(diagnose, "TRACE_BYTES", 2000):
            r = self.collect()
        self.assertLessEqual(len(r["text"]["trace.jsonl"]), 2000)
        self.assertIn('"hub_stop"', r["text"]["trace.jsonl"])
        self.assertIn("trace.jsonl", [m["what"] for m in r["missing"]])

    def test_the_folder_that_is_asked_for(self):
        start, ev = self.quiet()
        self.trace(start, ev)
        out = self.tmp / "case-1"
        r = self.collect(out=str(out))
        self.assertEqual(r["dir"], str(out))
        self.assertFalse((self.state / "nodes").exists())
        with self.assertRaises(diagnose.DiagnoseError):
            self.collect(out=str(out))                                                  # never into a folder with something in it

    def test_an_unknown_device_is_exit_2_and_leaves_nothing(self):
        start, ev = self.quiet()
        self.trace(start, ev)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main.main(["device", "diagnose", "nobody", "--state-dir", str(self.state)])
        self.assertEqual(code, 2)
        self.assertIn("nobody", err.getvalue())
        self.assertFalse((self.state / "nodes").exists())


class OnlineTests(Case):
    def online(self, handler, limit=20):
        """A connected device with a screen and a log; everything it is asked is noted."""
        calls = []

        async def run():
            hub = Hub(TOKEN)
            await hub.start()
            hubfile.write({"host": "127.0.0.1", "port": hub.port, "token": TOKEN, "pid": os.getpid()}, self.state / "hub.json")
            c = Client(NODE, "board-x", [
                {"id": "screen", "kind": "display.scene", "data": {}, "methods": ["show", "snapshot"],
                 "spec": {"width": 2, "height": 2, "palette": ["white", "black"], "font_tiers": ["small"], "max_elements": 4, "max_mask_bytes": 50, "refresh": "fast", "sleepy": False}},
                {"id": "log", "kind": "sys.log", "spec": {}, "data": {}, "methods": ["tail"]},
                {"id": "sleep", "kind": "node.sleep", "spec": {"deep": True}, "data": {}, "methods": ["hold"]},
                {"id": "debug", "kind": "sys.debug", "spec": {}, "data": {}, "methods": ["enable", "status"]}], TOKEN)

            async def rpc(source, req):
                calls.append(req["method"])
                return await handler(c, req)
            c.rpc_handler = rpc
            try:
                await c.connect("127.0.0.1", hub.port)
                with mock.patch.object(diagnose.ask_bounded, "__defaults__", (limit,)):
                    return await asyncio.to_thread(self.collect, now=time.time())
            finally:
                await c.close()
                await hub.stop()
        return asyncio.run(asyncio.wait_for(run(), 60)), calls

    @staticmethod
    async def answers(c, req):
        if req["method"] == "snapshot":
            from cli.imaging import sha256
            return {"width": 2, "height": 2, "format": "index8", "palette": ["white", "black"], "pixels": b"\x00\x01\x01\x00", "sha256": sha256(b"\x00\x01\x01\x00"), "node_id": c.node_id, "boot_id": c.boot_id}
        return {"lines": [{"seq": 1, "text": "I (5) boot"}, {"seq": 2, "text": "E (9) wifi: password=" + WIFI}], "epoch": 1, "next": 2, "dropped": 0, "more": False, "reset": False}

    def test_a_connected_device_adds_its_log_and_its_screen_and_is_only_read(self):
        r, calls = self.online(self.answers)
        self.assertTrue(r["online"])
        self.assertEqual(r["rule"], "log_errors")
        self.assertIn("I (5) boot", r["text"]["device.log"])
        self.assertNotIn(WIFI, r["text"]["device.log"] + r["text"]["summary.md"] + r["text"]["errors.txt"])
        self.assertIn("device.log: E (9) wifi", r["text"]["errors.txt"])
        self.assertIn("screen-screen.png", r["files"], r["missing"])
        self.assertTrue((Path(r["dir"]) / "screen-screen.png").read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(sorted(set(calls)), ["snapshot", "tail"])                      # no hold, no debug mode, nothing acknowledged

    def test_a_device_that_does_not_answer_costs_a_bounded_time(self):
        async def slow(c, req):
            await asyncio.sleep(30)
        t0 = time.monotonic()
        r, _ = self.online(slow, limit=1)
        self.assertLess(time.monotonic() - t0, 15)
        self.assertIn("no answer within 1 seconds", r["text"]["summary.md"])
        self.assertEqual(r["rule"], "no_data")                                          # no trace: not "nothing wrong was found"


if __name__ == "__main__":
    unittest.main()
