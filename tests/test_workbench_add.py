"""The workbench's add-a-device guide over HTTP (workbench/addview.py) against a Live Hub with simulated devices: the options, a simulated device,
a device the Hub sees but nobody added, network pairing, a USB write with a fake flasher, every failure in both languages. Never a real
device, never esptool; the secrets folder is a temporary one."""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import plugins
from hub.devices import load_pairing
from hub.hub import Hub
from tests import support_deploy as sd
from tests.support import ROOT, build
from tests.support_deploy import C6, EPAPER, MONO, TOKEN
from tests.test_add_device import FakeFlasher, physical
from tests.test_hub_devices import DevEnv
from tests.test_workbench import Http
from workbench import server
from workbench.core import Workbench
from tests.paths import TEST_BOARDS  # noqa: E402

FAST = {"online_s": 1.5, "show_s": 20.0, "button_s": 1.5}


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 150))


class Wb:
    def __init__(self, lan=False):
        self.env, self.lan = DevEnv(), lan

    async def __aenter__(self):
        self.secrets = tempfile.mkdtemp(prefix="ew-secrets-", dir="/var/tmp")
        self.patches = [mock.patch.object(plugins, "secrets_dir", lambda: Path(self.secrets))]
        if self.lan:
            self.patches.append(mock.patch.object(sd, "Hub", lambda t, trace=None: Hub(t, trace=trace, keys={"seed": b"s" * 32}, lan_listen=("127.0.0.1", 0))))
        for p in self.patches:
            p.start()
        env = await self.env.__aenter__()
        self.wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}, TEST_BOARDS, "attached")
        await self.wb.start()
        env.extra_clients.append(self.wb.client)
        self.wb.flasher = FakeFlasher()
        self.wb.add_timeouts = dict(FAST)
        self.srv = server.build(self.wb)
        await self.srv.start()
        self.http = Http(self.srv.port)
        return self

    async def __aexit__(self, *a):
        await self.srv.stop()
        await self.wb.stop()
        await self.env.__aexit__(*a)
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.secrets, True)

    async def until(self, fn, timeout=10.0):
        end = asyncio.get_running_loop().time() + timeout
        while True:
            v = fn()
            if asyncio.iscoroutine(v):
                v = await v
            if v:
                return v
            if asyncio.get_running_loop().time() > end:
                raise AssertionError("condition not met")
            await asyncio.sleep(0.05)

    async def wait_event(self, jid, step, timeout=20):
        for _ in range(int(timeout * 10)):
            st, v = await self.http.gj("/api/add/job/%s" % jid)
            if any(e["step"] == step for e in v["events"]):
                return v
            await asyncio.sleep(0.1)
        raise AssertionError("no %s event" % step)

    async def job(self, jid, lang="", timeout=30):
        suffix = "?lang=" + lang if lang else ""
        for _ in range(int(timeout * 10)):
            st, v = await self.http.gj("/api/add/job/%s%s" % (jid, suffix))
            if v["status"] != "running":
                return v
            await asyncio.sleep(0.1)
        raise AssertionError("job did not finish")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")


class Options(Base):
    def test_the_options_say_what_the_model_and_the_hub_allow(self):
        async def go():
            async with Wb() as t:
                await physical(t.env, "metal-1")
                await t.until(lambda: any(not d["added"] for d in t.wb.devices.devices))
                st, o = await t.http.gj("/api/add/options?model=seeed-reterminal-e1002")
                self.assertEqual((st, o["live"], o["usb"], o["model"]["id"]), (200, True, {"supported": True, "key": "e1002"}, "seeed-reterminal-e1002"))
                self.assertEqual(o["model"]["screen"]["width"], 800)
                self.assertEqual(o["pending"], [{"name": "metal-1", "board": EPAPER, "label": None}])
                st, o = await t.http.gj("/api/add/options?model=sim-mono-128x64")
                self.assertEqual(o["usb"], {"supported": False, "key": None})
                st, o = await t.http.gj("/api/add/options?model=nope&lang=zh-TW")
                self.assertEqual((st, o["code"]), (409, "no_such_model"))
                self.assertEqual(o["error"], "沒有 id 是 nope 的型號。請回上一步從清單裡選一個。")
                st, o = await t.http.gj("/api/add/options")
                self.assertEqual((st, o["live"]), (200, True))
        run(go())


class SimulatedDevice(Base):
    def test_a_simulated_device_goes_through_the_three_steps_and_ends_in_my_devices(self):
        async def go():
            async with Wb() as t:
                st, r = await t.http.post("/api/add/sim", {"model": EPAPER, "name": "desk-sim"})
                self.assertEqual((st, r), (200, {"ok": True, "node": "desk-sim"}))
                st, j = await t.http.post("/api/add/check", {"node": "desk-sim", "model": EPAPER})
                self.assertEqual((st, j["ok"]), (200, True))
                await t.wait_event(j["job"], "press")
                button = next(c["id"] for c in t.wb.nodes["desk-sim"]["caps"] if c["kind"] == "input.button")
                st, r = await t.http.post("/api/inject", {"node": "desk-sim", "cap": button, "value": "click"})
                self.assertEqual((st, r["ok"]), (200, True))
                v = await t.job(j["job"], "zh-TW")
                self.assertEqual((v["status"], v["result"]["ok"], v["result"]["has_png"]), ("done", True, True))
                self.assertEqual([e["step"] for e in v["events"]], ["online", "online_ok", "show", "show_ok", "press", "press_ok", "done"])
                self.assertEqual([e["text"] for e in v["events"]][:2], ["等裝置連上來…", "desk-sim 已連上。"])
                st, png = await t.http.get("/api/add/job/%s/screen.png" % j["job"])
                self.assertEqual((st, png[:4]), (200, b"\x89PNG"))
                st, f = await t.http.post("/api/add/finish", {"node": "desk-sim", "label": "Desk simulator"})
                self.assertEqual((st, f["ok"], f["device"]["label"], f["device"]["kind"]), (200, True, "Desk simulator", "sim"))
                self.assertEqual(f["message"], "desk-sim is in my devices now.".replace("desk-sim", "Desk simulator"))
                await t.until(lambda: any(d["name"] == "desk-sim" and d["label"] == "Desk simulator" for d in t.wb.devices.devices))
        run(go())

    def test_a_model_that_does_not_exist_and_a_name_in_use(self):
        async def go():
            async with Wb() as t:
                st, r = await t.http.post("/api/add/sim", {"model": "nope"})
                self.assertEqual((st, r["code"]), (409, "no_such_model"))
                st, r = await t.http.post("/api/add/sim", {})
                self.assertEqual((st, r["code"]), (400, "bad_request"))
                await t.http.post("/api/add/sim", {"model": MONO, "name": "same"})
                st, r = await t.http.post("/api/add/sim", {"model": MONO, "name": "same"})
                self.assertEqual(st, 409)
        run(go())


class ExistingDevice(Base):
    def test_a_device_the_hub_sees_is_checked_then_registered(self):
        async def go():
            async with Wb() as t:
                n = await physical(t.env, "metal-1")
                button = next(c["id"] for c in n.caps if c["kind"] == "input.button")
                st, j = await t.http.post("/api/add/check", {"node": "metal-1", "model": C6})
                v = await t.job(j["job"], "en")
                self.assertEqual((v["status"], v["result"]["code"]), ("failed", "model_mismatch"))
                self.assertEqual(v["result"]["error"], "This device says it is a %s, not a %s. Go back and choose %s." % (EPAPER, C6, EPAPER))
                st, j = await t.http.post("/api/add/check", {"node": "metal-1", "model": EPAPER})
                await t.wait_event(j["job"], "press")
                await n.inject(button, "click")
                v = await t.job(j["job"])
                self.assertEqual((v["status"], v["result"]["boot_id"] == n.client.boot_id, v["result"]["button"]["cap"]), ("done", True, button))
                self.assertFalse((next(d for d in t.wb.devices.devices if d["name"] == "metal-1"))["added"])      # checking registers nothing
                st, f = await t.http.post("/api/add/finish", {"node": "metal-1", "label": "Hall frame"})
                self.assertEqual((st, f["device"]["kind"], f["device"]["added"]), (200, "device", True))
                await t.until(lambda: any(d["name"] == "metal-1" and d["added"] for d in t.wb.devices.devices))
        run(go())

    def test_failures_say_what_happened_and_what_to_do_in_both_languages(self):
        async def go():
            async with Wb() as t:
                await physical(t.env, "metal-1")
                st, j = await t.http.post("/api/add/check", {"node": "ghost"})
                v = await t.job(j["job"], "en")
                self.assertEqual((v["result"]["code"], v["result"]["params"]), ("not_online", {"seconds": 1}))
                self.assertEqual(v["result"]["error"], "The device did not connect within 1 seconds. Check its power, its Wi-Fi and the Hub address, then check again.")
                st, j = await t.http.post("/api/add/check", {"node": "ghost"})
                v = await t.job(j["job"], "zh-TW")
                self.assertEqual(v["result"]["error"], "裝置在 1 秒內沒有連上來。請檢查它的電源、Wi-Fi 和 Hub 位址，再驗收一次。")
                st, j = await t.http.post("/api/add/check", {"node": "metal-1"})                 # nobody presses
                v = await t.job(j["job"], "zh-TW")
                self.assertEqual(v["result"]["code"], "no_button")
                self.assertIn("睡眠中的裝置只在剛醒來時才聽得到", v["result"]["error"])
                st, f = await t.http.post("/api/add/finish", {"node": "ghost"})
                self.assertEqual((st, f["code"]), (409, "no_such_device"))
                st, f = await t.http.post("/api/add/check", {})
                self.assertEqual((st, f["code"]), (400, "bad_request"))
        run(go())

    def test_one_step_at_a_time_and_unknown_jobs(self):
        async def go():
            async with Wb() as t:
                t.wb.add_timeouts = {"online_s": 3.0, "show_s": 5.0, "button_s": 3.0}
                st, j = await t.http.post("/api/add/check", {"node": "ghost"})
                st, busy = await t.http.post("/api/add/check?lang=zh-TW", {"node": "ghost"})
                self.assertEqual((st, busy["code"], busy["error"]), (409, "busy", "還有另一個加入裝置的步驟在進行，請等它做完。"))
                await t.job(j["job"])
                st, v = await t.http.gj("/api/add/job/deadbeef?lang=zh-TW")
                self.assertEqual((st, v["code"]), (404, "job_gone"))
                st, png = await t.http.get("/api/add/job/%s/screen.png" % j["job"])
                self.assertEqual(st, 404)
        run(go())


class Pairing(Base):
    def test_pair_and_unpair(self):
        async def go():
            async with Wb() as t:
                st, r = await t.http.post("/api/add/pair", {"name": "frame-7"})
                self.assertEqual((st, r["ok"], r["node"], len(r["key"]), r["listening"]), (200, True, "frame-7", 64, False))
                st, r2 = await t.http.post("/api/add/pair?lang=zh-TW", {"name": "frame-7"})
                self.assertEqual((st, r2["code"], r2["error"]), (409, "name_taken", "已經有一台裝置用這個 id 了，請換一個。"))
                st, r2 = await t.http.post("/api/add/pair", {"name": "a b"})
                self.assertEqual((st, r2["code"]), (400, "bad_node_name"))
                st, u = await t.http.post("/api/add/unpair", {"name": "frame-7"})
                self.assertEqual((st, u["ok"]), (200, True))
                st, r = await t.http.post("/api/add/pair", {"name": "frame-7"})                  # free again
                self.assertEqual(st, 200)
        run(go())

    def test_unpair_says_whether_the_key_was_withdrawn_and_keeps_it_for_a_device_that_has_connected(self):
        async def go():
            async with Wb() as t:
                def keys():
                    return sorted(load_pairing(t.env.state_path))
                await t.http.post("/api/add/pair", {"name": "frame-7"})
                self.assertEqual(keys(), ["frame-7"])
                st, u = await t.http.post("/api/add/unpair", {"name": "frame-7"})
                self.assertEqual((st, u, keys()), (200, {"ok": True, "withdrawn": True}, []))
                st, u = await t.http.post("/api/add/unpair", {"name": "frame-7"})             # nothing left to withdraw
                self.assertEqual((st, u), (200, {"ok": True, "withdrawn": False}))
                await t.http.post("/api/add/pair", {"name": "frame-8"})
                await t.env.add_node("frame-8", EPAPER)                                        # it connects while the guide is open
                st, u = await t.http.post("/api/add/unpair", {"name": "frame-8"})
                self.assertEqual((st, u, keys()), (200, {"ok": True, "withdrawn": False}, ["frame-8"]))
        run(go())

    def test_a_sim_hub_without_my_devices_says_so(self):
        async def go():
            from tests.support_async import TOKEN as SIM_TOKEN, HubEnv
            from tests.test_workbench import Http as H
            async with HubEnv(self) as env:
                wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": SIM_TOKEN}, TEST_BOARDS, "attached")
                await wb.start()
                srv = server.build(wb)
                await srv.start()
                try:
                    http = H(srv.port)
                    st, r = await http.post("/api/add/pair?lang=en", {"name": "x1"})
                    self.assertEqual((st, r["code"]), (409, "not_live"))
                    st, o = await http.gj("/api/add/options")
                    self.assertEqual(o["live"], False)
                    st, r = await http.post("/api/add/sim", {"model": MONO})                       # simulated devices are the live Hub's: a Hub without one cannot make them
                    self.assertEqual(st, 409)
                finally:
                    await srv.stop()
                    await wb.stop()
        run(go())


class UsbWrite(Base):
    def test_the_write_runs_only_in_the_job_and_backup_comes_first(self):
        async def go():
            async with Wb(lan=True) as t:
                st, j = await t.http.post("/api/add/usb", {"model": "seeed-reterminal-e1002", "name": "frame-9", "ssid": "Home", "password": "secret pw"})
                self.assertEqual((st, j["ok"]), (200, True))
                v = await t.job(j["job"], "en")
                self.assertEqual(v["status"], "done", v)
                self.assertEqual([e["step"] for e in v["events"]], ["pair", "build", "backup", "backup_ok", "flash", "flash_ok"])
                self.assertEqual([e["text"] for e in v["events"]][1:3], ["Building the firmware…", "Backing up the factory firmware…"])
                self.assertEqual([c[0] for c in t.wb.flasher.calls], ["build", "backup", "flash"])
                self.assertEqual(t.wb.flasher.calls[2][2], "/var/tmp/fake-backup.bin")
                env_path = Path(t.secrets) / "edgeweave-frame-9.env"
                self.assertEqual(oct(env_path.stat().st_mode & 0o777), "0o600")
                self.assertEqual(t.wb.flasher.calls[0][2], str(env_path))
                text = json.dumps(v)
                self.assertNotIn("secret pw", text)                                      # the password never comes back to the page
                self.assertTrue(any(h for h in t.env.hub.keys.by_name if h == "frame-9"))
        run(go())

    def test_each_failure_stops_before_the_next_step_and_leaves_no_key_when_nothing_was_written(self):
        async def go():
            async with Wb(lan=True) as t:
                for stage, code, calls in (("build", "build_failed", ["build"]), ("backup", "backup_failed", ["build", "backup"]), ("flash", "flash_failed", ["build", "backup", "flash"])):
                    t.wb.flasher = FakeFlasher(fail=stage)
                    st, j = await t.http.post("/api/add/usb", {"model": "seeed-reterminal-e1002", "name": "frame-%s" % stage, "ssid": "Home", "password": "pw"})
                    v = await t.job(j["job"], "zh-TW")
                    self.assertEqual((v["status"], v["result"]["code"]), ("failed", code), v)
                    self.assertEqual([c[0] for c in t.wb.flasher.calls], calls)
                self.assertIn("/var/tmp/fake-backup.bin", v["result"]["error"])                  # the failed write names the backup
                self.assertIn("weave device restore", v["result"]["error"])
        run(go())

    def test_refusals_before_anything_starts(self):
        async def go():
            async with Wb() as t:                                                               # a Hub that is not on the network
                st, j = await t.http.post("/api/add/usb", {"model": "seeed-reterminal-e1002", "name": "frame-1", "ssid": "w", "password": "p"})
                v = await t.job(j["job"], "en")
                self.assertEqual((v["result"]["code"], t.wb.flasher.calls), ("no_lan", []))
                self.assertEqual(sorted(os.listdir(t.secrets)), [])
                for body, code in (({"model": "sim-mono-128x64", "name": "x1", "ssid": "w", "password": "p"}, "usb_unsupported"),
                                   ({"model": "seeed-reterminal-e1002", "name": "x1", "ssid": "", "password": "p"}, "no_wifi"),
                                   ({"model": "seeed-reterminal-e1002", "name": "x1", "ssid": "w"}, "no_wifi")):
                    st, j = await t.http.post("/api/add/usb", body)
                    v = await t.job(j["job"], "en")
                    self.assertEqual((v["status"], v["result"]["code"]), ("failed", code))
                self.assertEqual(t.wb.flasher.calls, [])
        run(go())


GUIDE = """
const calls = [], listeners = {};
globalThis.window = globalThis;
globalThis.addEventListener = (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); };
globalThis.T = k => k;
globalThis.location = { hash: '' };
let release = null;
globalThis.EW = { api: async (path, body, keepalive) => {
    calls.push([path, body && body.name, !!keepalive]);
    if (path === '/api/add/pair') { if (globalThis.SLOW) await new Promise(ok => { release = ok; }); return { node: body.name, key: 'k' }; }
    return { ok: true, withdrawn: true, message: 'm' }; },
  act: async fn => fn(), toast: () => {} };
require(%s);
const P = window.AddDevice.Page;
const open = () => { P.s = { step: 2, mode: 'network', name: 'frame-1', label: '', pair: null }; P.body = { isConnected: true, replaceChildren() {} }; P.draw = () => {}; };
const unpairs = () => calls.filter(c => c[0] === '/api/add/unpair');
(async () => {
  const out = {};
  open(); await P.leave(); out.no_key = unpairs().length;
  open(); await P.makeKey(); await P.leave(); await P.leave(); out.cancel = unpairs().slice(); calls.length = 0;
  open(); await P.makeKey(); listeners.pagehide.forEach(f => f({})); out.pagehide = unpairs().slice(); calls.length = 0;
  open(); globalThis.SLOW = true; const p = P.makeKey(); await P.leave(); out.before_answer = unpairs().length; release(); await p; out.late_answer = unpairs().slice(); calls.length = 0;
  globalThis.SLOW = false; open(); await P.makeKey(); P.s.node = 'frame-1'; P.s.step = 3; await P.finish(); await P.leave(); out.finished = unpairs().length;
  process.stdout.write(JSON.stringify(out));
})();
"""


@unittest.skipIf(shutil.which("node") is None, "no node on this computer")
class LeavingTheGuide(unittest.TestCase):
    def test_a_key_nobody_used_is_withdrawn_when_the_guide_is_left(self):
        static = ROOT / "workbench" / "static"
        r = subprocess.run(["node", "-e", GUIDE % json.dumps(str(static / "add.js"))], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        call = ["/api/add/unpair", "frame-1", True]
        self.assertEqual(json.loads(r.stdout), {"no_key": 0, "cancel": [call], "pagehide": [call], "before_answer": 0, "late_answer": [call], "finished": 0})
        self.assertRegex((static / "app.js").read_text(encoding="utf-8"), r"view\.leave\(\)")          # the router tells the page that it is left


class Pages(unittest.TestCase):
    def test_the_guide_never_writes_to_a_device_by_itself(self):
        src = (ROOT / "workbench" / "addview.py").read_text(encoding="utf-8")
        for bad in ("esptool", "subprocess", "/dev/"):
            self.assertNotIn(bad, src)
        self.assertEqual(src.count("run_usb"), 1)                    # the one call, inside the usb job


if __name__ == "__main__":
    unittest.main()
