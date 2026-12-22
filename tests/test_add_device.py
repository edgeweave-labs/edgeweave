"""Adding a device (cli/adddevice.py, hub.devices.pair): the key made for a network device, USB writing with a fake flasher, the check with a
simulated device, registering, and `weave device add`. Nothing here touches a real device, a serial port or esptool."""
import asyncio
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import contract
import i18n
from cli import adddevice as ad
from cli import report
from hub.client import Client
from hub.devices import NAME_RE, PAIRING_FILE, load_pairing
from tests.fake_device.node import FakeDevice, SysDebug
from tests.support import ROOT, build
from tests.support_deploy import C6, EPAPER, MONO, TOKEN
from tests.test_hub_devices import DevEnv, conforms


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 150))


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")


async def physical(env, name, board=EPAPER, press_on=None):
    """A device that does not say it is simulated (no sim.control): the Hub lists it as not added yet. Returns the FakeDevice."""
    n = FakeDevice(board, name, TOKEN)
    n.caps = [c for c in n.caps if c["kind"] != "sim.control"]
    await n.connect("127.0.0.1", env.hub.port)
    env.nodes[name] = n
    await env.settle()
    return n


class FakeFlasher:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def build(self, key, env_path):
        self.calls.append(("build", key, env_path))
        if self.fail == "build":
            raise ad.AddError("build_failed", detail="no toolchain")

    def backup(self, key, port=None, wait=120):
        self.calls.append(("backup", key, port))
        if self.fail == "backup":
            raise ad.AddError("backup_failed", detail="no serial port")
        return {"backup": "/var/tmp/fake-backup.bin", "sha256": "ab" * 32}

    def flash(self, key, backup, port=None, wait=120):
        self.calls.append(("flash", key, backup, port))
        if self.fail == "flash":
            raise ad.AddError("flash_failed", detail="write error", backup=backup)


class Pairing(Base):
    def test_pair_makes_a_key_the_hub_accepts_and_remembers(self):
        async def go():
            async with DevEnv() as env:
                r = await env.dev("pair", node="kitchen-1")
                conforms(self, "pair", r)
                self.assertEqual((r["ok"], r["node"], len(r["key"]), r["listening"], r["node_id"].startswith("0x")), (True, "kitchen-1", 64, False, True))
                self.assertIn(bytes.fromhex(r["key"]), [v for v in env.hub.keys.by_name.values()])
                path = env.state_path / PAIRING_FILE
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(load_pairing(env.state_path), {"kitchen-1": bytes.fromhex(r["key"])})
                self.assertIn("device_paired", [e["ev"] for e in env.hub.trace.events])
                # a second device, a taken id, a bad id
                r2 = await env.dev("pair", node="kitchen-2")
                self.assertNotEqual(r["key"], r2["key"])
                self.assertEqual((await env.dev("pair", node="kitchen-1"))["code"], "name_taken")
                for bad in ("", "a b", "-x", "x" * 33, "über", "a/b", "../x"):
                    self.assertEqual((await env.dev("pair", node=bad))["code"], "bad_node_name", bad)
                await env.add_node("e1", EPAPER)
                self.assertEqual((await env.dev("pair", node="e1"))["code"], "name_taken")                  # a device the Hub knows
                # unpair: only a key nobody used
                u = await env.dev("unpair", node="kitchen-2")
                conforms(self, "unpair", u)
                self.assertTrue(u["ok"])
                self.assertEqual(sorted(load_pairing(env.state_path)), ["kitchen-1"])
                self.assertNotIn("kitchen-2", env.hub.keys.by_name)
                self.assertEqual((await env.dev("unpair", node="kitchen-2"))["code"], "not_paired")
        run(go())

    def test_the_pairing_file_is_read_again_at_the_next_start_and_the_secrets_file_wins(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            self.assertEqual(load_pairing(d), {})
            (Path(d) / PAIRING_FILE).write_text("not json")
            self.assertEqual(load_pairing(d), {})
            (Path(d) / PAIRING_FILE).write_text(json.dumps({"a-1": "11" * 32, "bad name": "22" * 32, "b": "zz"}))
            self.assertEqual(load_pairing(d), {"a-1": bytes.fromhex("11" * 32)})
        src = (ROOT / "hub" / "stack.py").read_text(encoding="utf-8")
        self.assertIn("{**load_pairing(self.state.path), **hub_auth.keys_from_env(", src)

    def test_a_device_with_the_made_key_connects_over_the_hmac_listener(self):
        from hub.hub import Hub
        from hub.trace import Trace
        import tests.support_deploy as sd

        def lan_hub(token, trace=None):
            return Hub(token, trace=trace, keys={"seed": b"s" * 32}, lan_listen=("127.0.0.1", 0))

        async def go():
            with mock.patch.object(sd, "Hub", lan_hub):
                async with DevEnv() as env:
                    r = await env.dev("pair", node="net-1")
                    self.assertEqual((r["listening"], r["hub_host"]), (True, "127.0.0.1"))
                    self.assertEqual(r["hub_port"], env.hub.lan_port)
                    n = FakeDevice(EPAPER, "net-1", "", key=bytes.fromhex(r["key"]))
                    n.caps = [c for c in n.caps if c["kind"] != "sim.control"]
                    await n.connect("127.0.0.1", env.hub.lan_port)
                    env.nodes["net-1"] = n
                    await env.settle()
                    d = await env.device("net-1")
                    self.assertEqual((d["online"], d["added"], d["board"]), (True, False, EPAPER))
                    # a device with another key is refused
                    wrong = FakeDevice(EPAPER, "net-2", "", key=b"x" * 32)
                    with self.assertRaises(Exception):
                        await asyncio.wait_for(wrong.connect("127.0.0.1", env.hub.lan_port), 5)
                    # and prepare_usb refuses to write when the Hub is not on the network, leaving no key behind
        run(go())

    def test_the_contract_lists_the_new_methods(self):
        c = contract.load()["capabilities"]["hub.devices"]
        self.assertEqual(sorted(c["methods"]), ["ble", "list", "pair", "remove", "rename", "restore", "sim_add", "sim_remove", "sim_wake", "unpair"])


class Usb(Base):
    def test_the_boards_with_firmware_are_the_ones_of_the_device_command(self):
        self.assertEqual(ad.usb_support("seeed-reterminal-e1002"), {"supported": True, "key": "e1002"})
        self.assertEqual(ad.usb_support("sim-mono-128x64"), {"supported": False, "key": None})

    def test_prepare_writes_the_secrets_file_privately_and_refuses_the_wrong_cases(self):
        async def go():
            from tests.support_deploy import TOKEN
            from hub.hub import Hub
            import tests.support_deploy as sd
            with tempfile.TemporaryDirectory(dir="/var/tmp") as folder:
                with mock.patch.object(sd, "Hub", lambda t, trace=None: Hub(t, trace=trace, keys={"seed": b"s" * 32}, lan_listen=("127.0.0.1", 0))):
                    async with DevEnv() as env:
                        hub = ad.HubCalls(env.tool)
                        prep = await ad.prepare_usb(hub, "seeed-reterminal-e1002", "frame-1", "Home Wi-Fi", "pa ss word", folder)
                        self.assertEqual(prep["key"], "e1002")
                        path = Path(prep["env"])
                        self.assertEqual((path.parent, path.name, stat.S_IMODE(path.stat().st_mode)), (Path(folder), "edgeweave-frame-1.env", 0o600))
                        from hub import auth
                        vals = auth.load_env(path)
                        self.assertEqual((vals["EDGEWEAVE_WIFI_SSID"], vals["EDGEWEAVE_WIFI_PASSWORD"], vals["EDGEWEAVE_NODE_NAME"]), ("Home Wi-Fi", "pa ss word", "frame-1"))
                        self.assertEqual(vals["EDGEWEAVE_NODE_KEY"], prep["pair"]["key"])
                        self.assertEqual((vals["EDGEWEAVE_HUB_HOST"], int(vals["EDGEWEAVE_HUB_PORT"])), ("127.0.0.1", env.hub.lan_port))
                        self.assertEqual(sorted(auth.keys_from_env(vals)), ["frame-1"])
                        for model, ssid, pw, code in (("sim-mono-128x64", "w", "p", "usb_unsupported"), ("seeed-reterminal-e1002", "", "p", "no_wifi"),
                                                      ("seeed-reterminal-e1002", "w", "", "no_wifi")):
                            with self.assertRaises(ad.AddError) as cm:
                                await ad.prepare_usb(hub, model, "frame-2", ssid, pw, folder)
                            self.assertEqual(cm.exception.code, code)
                        self.assertEqual(sorted(load_pairing(env.state_path)), ["frame-1"])        # nothing was left behind by the refusals
                        with self.assertRaises(ad.AddError) as cm:
                            await ad.prepare_usb(hub, "seeed-reterminal-e1002", "frame-1", "w", "p", folder)
                        self.assertEqual(cm.exception.code, "name_taken")
                        with self.assertRaises(ad.AddError) as cm:
                            ad.env_text("x", "k", "multi\nline", "p", "h", 1)
                        self.assertEqual(cm.exception.code, "bad_request")
            # a Hub that is not on the network: the key made for the attempt is withdrawn again
            async with DevEnv() as env:
                with tempfile.TemporaryDirectory(dir="/var/tmp") as folder2:
                    with self.assertRaises(ad.AddError) as cm:
                        await ad.prepare_usb(ad.HubCalls(env.tool), "seeed-reterminal-e1002", "frame-3", "w", "p", folder2)
                    self.assertEqual(cm.exception.code, "no_lan")
                    self.assertEqual(load_pairing(env.state_path), {})
                    self.assertEqual(list(Path(folder2).iterdir()), [])
        run(go())

    def test_the_order_is_build_then_backup_then_flash_and_a_failure_stops_the_rest(self):
        events = []
        f = FakeFlasher()
        out = ad.run_usb(f, "e1002", "/x.env", "/dev/null-port", events.append)
        self.assertEqual([c[0] for c in f.calls], ["build", "backup", "flash"])
        self.assertEqual(f.calls[2][2], "/var/tmp/fake-backup.bin")                  # flash gets the backup that was just saved
        self.assertEqual(f.calls[1][2], "/dev/null-port")
        self.assertEqual([e["step"] for e in events], ["build", "backup", "backup_ok", "flash", "flash_ok"])
        self.assertEqual(out, {"backup": "/var/tmp/fake-backup.bin"})
        for stage, after in (("build", []), ("backup", ["build"]), ("flash", ["build", "backup"])):
            f = FakeFlasher(fail=stage)
            with self.assertRaises(ad.AddError) as cm:
                ad.run_usb(f, "e1002", "/x.env", None, lambda e: None)
            self.assertEqual(cm.exception.code, stage + ("_failed"))
            self.assertEqual([c[0] for c in f.calls], after + [stage])               # nothing after the failing step ran

    def test_a_backup_without_a_file_is_never_followed_by_a_write(self):
        class Silent(FakeFlasher):
            def backup(self, *a, **k):
                self.calls.append(("backup",))
                return {"backup": None}
        f = Silent()
        with self.assertRaises(ad.AddError) as cm:
            ad.run_usb(f, "e1002", None, None, lambda e: None)
        self.assertEqual(cm.exception.code, "backup_failed")
        self.assertNotIn("flash", [c[0] for c in f.calls])

    def test_the_real_flasher_only_runs_weave_device_commands_with_the_right_flags(self):
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            sub = argv[2]
            body = {"build": {"ok": True}, "backup": {"ok": True, "backup": "/var/tmp/bk.bin", "sha256": "cd" * 32}, "flash": {"ok": True}}[sub]
            return mock.Mock(returncode=0, stdout=json.dumps(body), stderr="")
        fl = ad.CliFlasher(weave="/path/weave", runner=runner)
        with tempfile.NamedTemporaryFile(dir="/var/tmp", suffix=".bin") as bk:
            fl.build("e1002", "/s/e.env")
            with mock.patch.object(ad.Path, "exists", return_value=True):
                b = fl.backup("e1002", "/dev/ttyX", wait=5)
            fl.flash("e1002", bk.name, "/dev/ttyX", wait=5)
        self.assertEqual(calls[0], ["/path/weave", "device", "build", "e1002", "--env", "/s/e.env", "--json"])
        self.assertEqual(calls[1], ["/path/weave", "device", "backup", "e1002", "--execute", "--wait", "5", "--port", "/dev/ttyX", "--json"])
        self.assertEqual(calls[2][:6], ["/path/weave", "device", "flash", "e1002", "--backup", bk.name])
        self.assertIn("--execute", calls[2])
        self.assertEqual(b["backup"], "/var/tmp/bk.bin")
        for c in calls:
            self.assertFalse(any("esptool" in x for x in c))
        # failures become plain codes with the reason, and a failing flash names the backup
        bad = ad.CliFlasher(weave="w", runner=lambda argv, **kw: mock.Mock(returncode=1, stdout=json.dumps({"ok": False, "blocked_by": ["no build"]}), stderr=""))
        for fn, code in ((lambda: bad.build("e1002", "e"), "build_failed"), (lambda: bad.backup("e1002"), "backup_failed"), (lambda: bad.flash("e1002", "/b.bin"), "flash_failed")):
            with self.assertRaises(ad.AddError) as cm:
                fn()
            self.assertEqual((cm.exception.code, cm.exception.params["detail"]), (code, "no build"))
        with self.assertRaises(ad.AddError) as cm:
            bad.flash("e1002", "/b.bin")
        self.assertEqual(cm.exception.params["backup"], "/b.bin")

    def test_the_plan_of_the_real_flash_command_changes_nothing(self):
        # plan only: `weave device flash` without --execute (needs a verified backup to be unblocked, so it reports what blocks it)
        env = {**os.environ, "EDGEWEAVE_STATE_DIR": "/var/tmp/ew-nonexistent-state"}
        with mock.patch.dict(os.environ, env):
            plan = ad.CliFlasher().plan("e1002", "/var/tmp/no-such-backup.bin")
        self.assertTrue(plan["blocked_by"])
        self.assertTrue(plan["steps"])
        self.assertTrue(any("備份" in x or "backup" in x.lower() for x in plan["blocked_by"]))


class Check(Base):
    def test_a_simulated_device_shows_the_test_screen_reads_it_back_and_answers_a_button(self):
        async def go():
            async with DevEnv() as env:
                n = await env.add_node("e1", EPAPER)
                events, tasks = [], []
                button = next(c["id"] for c in n.caps if c["kind"] == "input.button")

                def emit(ev):
                    events.append(ev["step"])
                    if ev["step"] == "press":
                        tasks.append(asyncio.ensure_future(n.inject(button, "click")))
                res = await ad.check_device(env.tool, "e1", emit, online_s=5, show_s=20, button_s=5, expect_board=EPAPER)
                await asyncio.gather(*tasks)
                self.assertEqual(events, ["online", "online_ok", "show", "show_ok", "press", "press_ok", "done"])
                self.assertEqual((res["screen"]["width"], res["screen"]["height"], res["screen"]["png"][:4]), (200, 200, b"\x89PNG"))
                self.assertEqual(len(res["screen"]["sha256"]), 64)
                self.assertEqual(res["button"]["cap"], button)
                self.assertEqual(res["boot_id"], n.client.boot_id)
        run(go())

    def test_each_failure_has_its_own_code(self):
        async def go():
            async with DevEnv() as env:
                n = await env.add_node("e1", EPAPER)
                with self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "ghost", lambda e: None, online_s=0.5)
                self.assertEqual((cm.exception.code, cm.exception.params["seconds"]), ("not_online", 0))
                with self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "e1", lambda e: None, online_s=5, expect_board=C6)
                self.assertEqual((cm.exception.code, cm.exception.params), ("model_mismatch", {"board": EPAPER, "model": C6}))
                with self.assertRaises(ad.AddError) as cm:                      # nobody presses
                    await ad.check_device(env.tool, "e1", lambda e: None, online_s=5, show_s=20, button_s=0.6)
                self.assertEqual(cm.exception.code, "no_button")
                with mock.patch("cli.testscreen.build", return_value=None), self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "e1", lambda e: None, online_s=5)
                self.assertEqual(cm.exception.code, "screen_rejected")
                bad_scene = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 999, "h": 10, "color": "black", "filled": True}]}
                with mock.patch("cli.testscreen.build", return_value=contract.checker().check("Scene", bad_scene)), self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "e1", lambda e: None, online_s=5, show_s=20)
                self.assertEqual(cm.exception.code, "screen_rejected")           # the device itself refused it
                self.assertTrue(cm.exception.params["detail"])
                real = ad.lib().render

                def other(spec, scene):
                    r, fb = real(spec, scene)
                    return r, bytes(len(bytes(fb)))                              # a blank framebuffer: not what the device drew
                with mock.patch.object(ad, "lib", lambda: mock.Mock(render=other)), self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "e1", lambda e: None, online_s=5, show_s=20)
                self.assertEqual(cm.exception.code, "screen_mismatch")
        run(go())

    def test_a_press_from_before_the_check_does_not_count(self):
        async def go():
            async with DevEnv() as env:
                n = await env.add_node("e1", EPAPER)
                button = next(c["id"] for c in n.caps if c["kind"] == "input.button")
                await n.inject(button, "click")                                  # long ago: the Hub may replay it to a new subscriber
                with self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "e1", lambda e: None, online_s=5, show_s=20, button_s=1.2)
                self.assertEqual(cm.exception.code, "no_button")
        run(go())

    def test_a_board_without_screen_or_buttons_skips_those_steps(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("h", "host-services")
                events = []
                res = await ad.check_device(env.tool, "h", lambda e: events.append(e["step"]), online_s=5, button_s=1)
                self.assertEqual(events, ["online", "online_ok", "skip_screen", "skip_button", "done"])
                self.assertEqual((res["screen"], res["button"]), (None, None))
        run(go())

    def test_a_touch_screen_counts_a_tap_as_the_press(self):
        async def go():
            async with DevEnv() as env:
                n = await env.add_node("c1", C6)
                touch = next(c["id"] for c in n.caps if c["kind"] == "input.touch")
                tasks = []

                def emit(ev):
                    if ev["step"] == "press":
                        tasks.append(asyncio.ensure_future(n.inject(touch, {"kind": "tap", "x": 10, "y": 10})))
                res = await ad.check_device(env.tool, "c1", emit, online_s=5, show_s=20, button_s=5)
                await asyncio.gather(*tasks)
                self.assertEqual(res["button"]["cap"], touch)
        run(go())


    async def own_screen_device(self, env, board, prepare=lambda n, prov: None):
        """A device with a system layer of its own, as the Metalio: it declares sys.install; the picture of the Hub is accepted and kept, and drawn when `open()` is called."""
        n = FakeDevice(board, "pda", TOKEN)
        n.caps.append({"id": "install", "kind": "sys.install", "spec": {}, "methods": ["list"], "data": {}})
        prov = next(p for p in n.providers.values() if p.kind == "display.scene")
        draw, kept = prov.m_show, []

        def m_show(args):
            kept.append(args)
            return {"ok": True}
        prov.m_show = m_show
        prepare(n, prov)
        await n.connect("127.0.0.1", env.hub.port)
        env.nodes["pda"] = n
        await env.settle()
        return n, lambda: draw(kept[-1]), kept

    def test_a_device_that_keeps_its_screen_for_its_own_apps_asks_the_person_to_open_the_picture(self):
        """The device says ok to a picture it does not draw (its own page is in front): that is not a failed screen, and a restart does not change it."""
        async def go():
            async with DevEnv() as env:
                n, open_picture, kept = await self.own_screen_device(env, C6)
                touch = next(c["id"] for c in n.caps if c["kind"] == "input.touch")
                events, tasks = [], []

                def emit(ev):
                    events.append(ev)
                    if ev["step"] == "open":
                        open_picture()
                    if ev["step"] == "press":
                        tasks.append(asyncio.ensure_future(n.inject(touch, {"kind": "tap", "x": 10, "y": 10})))
                with mock.patch.object(ad, "OPEN_POLL_SECONDS", 0.05):
                    res = await ad.check_device(env.tool, "pda", emit, online_s=5, show_s=20, button_s=5)
                await asyncio.gather(*tasks)
                self.assertEqual([e["step"] for e in events], ["online", "online_ok", "show", "open", "show_ok", "press", "press_ok", "done"])
                self.assertEqual((res["screen"]["read_back"], len(kept)), (True, 1))
                self.assertIn("遠端畫面", ad.progress_text(events[3], "zh-TW"))
                self.assertEqual(ad.progress_text(events[5], "zh-TW"), i18n.t("dev.add.check.press_touch", "zh-TW"))      # a key of it leaves the picture: a tap is asked for
        run(go())

    def test_a_picture_nobody_opens_says_so_and_does_not_ask_for_a_restart(self):
        async def go():
            async with DevEnv() as env:
                await self.own_screen_device(env, C6)
                with mock.patch.object(ad, "OPEN_POLL_SECONDS", 0.05), self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "pda", lambda e: None, online_s=5, show_s=20, button_s=0.4)
                self.assertEqual(cm.exception.code, "screen_not_opened")
        run(go())
        for code in ("screen_mismatch", "screen_not_opened"):
            self.assertNotIn("重開機", i18n.t("dev.add.err." + code, "zh-TW", seconds=1))
            self.assertNotIn("restart", i18n.t("dev.add.err." + code, "en", seconds=1))

    async def in_debug_mode(self, env, board, lifts):
        """The same device with Debug Mode on: its mark is on every picture. `lifts`: the firmware can read the scene back without the mark (snapshot scene=true); an older one does not look at that argument."""
        asked = []

        def prepare(n, prov):
            real = prov.m_snapshot

            def m_snapshot(args):
                asked.append(dict(args))
                r = real({})
                if lifts and args.get("scene"):
                    return r
                px = bytes(1 if v == 0 else 0 for v in r["pixels"][20:40])
                px = r["pixels"][:20] + px + r["pixels"][40:]
                return dict(r, pixels=px, sha256=hashlib.sha256(px).hexdigest())
            prov.m_snapshot = m_snapshot
            if not any(c["kind"] == "sys.debug" for c in n.caps):
                n.caps.append({"id": "dbg", "kind": "sys.debug", "spec": {}, "methods": ["status"], "data": {}})
                n.providers["dbg"] = SysDebug(n, "dbg", "sys.debug", {})
            dbg = next(p for p in n.providers.values() if p.kind == "sys.debug")
            dbg.m_status = lambda args: {"enabled": True, "on_power": True, "budget_left_min": 30}
        n, open_picture, _kept = await self.own_screen_device(env, board, prepare)
        return n, open_picture, asked

    def test_the_mark_of_debug_mode_is_not_a_difference(self):
        """The scene is compared pixel by pixel, all of it: the device takes its own mark out of what it reads back."""
        async def go():
            async with DevEnv() as env:
                n, open_picture, asked = await self.in_debug_mode(env, C6, lifts=True)
                touch = next(c["id"] for c in n.caps if c["kind"] == "input.touch")
                tasks = []

                def emit(ev):
                    if ev["step"] == "open":
                        open_picture()
                    if ev["step"] == "press":
                        tasks.append(asyncio.ensure_future(n.inject(touch, {"kind": "tap", "x": 10, "y": 10})))
                with mock.patch.object(ad, "OPEN_POLL_SECONDS", 0.05):
                    res = await ad.check_device(env.tool, "pda", emit, online_s=5, show_s=20, button_s=5)
                await asyncio.gather(*tasks)
                self.assertTrue(res["screen"]["read_back"])
                self.assertIn({"scene": True}, asked)
        run(go())

    def test_a_firmware_that_cannot_take_the_mark_out_says_to_close_debug_mode_at_once(self):
        async def go():
            async with DevEnv() as env:
                await self.in_debug_mode(env, C6, lifts=False)
                steps = []
                with mock.patch.object(ad, "OPEN_POLL_SECONDS", 0.05), self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "pda", lambda ev: steps.append(ev["step"]), online_s=5, show_s=20, button_s=30)
                self.assertEqual(cm.exception.code, "screen_debug_mark")
                self.assertNotIn("open", steps)                                 # nobody is sent to the device for a check that cannot pass
        run(go())
        self.assertIn("除錯模式", i18n.t("dev.add.err.screen_debug_mark", "zh-TW"))

    def test_a_device_without_debug_mode_is_asked_as_before(self):
        async def go():
            async with DevEnv() as env:
                n = await physical(env, "plain", C6)
                n.caps = [c for c in n.caps if c["kind"] != "sys.debug"]
                prov = next(p for p in n.providers.values() if p.kind == "display.scene")
                real, asked = prov.m_snapshot, []
                prov.m_snapshot = lambda args: (asked.append(dict(args)), real(args))[1]
                with self.assertRaises(ad.AddError) as cm:
                    await ad.check_device(env.tool, "plain", lambda ev: None, online_s=5, show_s=20, button_s=0.3)
                self.assertEqual(cm.exception.code, "no_button")
                self.assertEqual(asked, [{}])
        run(go())

    def test_an_image_only_screen_gets_the_test_screen_drawn_on_the_host(self):
        # The AI Passport recovery node: no fonts, images only, no snapshot. With snapshot (the simulator) the host's drawing is read back exactly.
        from tests.test_hostrender import BOARD
        async def go():
            with tempfile.TemporaryDirectory() as d:
                board = Path(d) / "test-image-only.toml"
                board.write_text(BOARD)
                async with DevEnv() as env:
                    for name, keep_snapshot in (("ro", True), ("toy", False)):
                        n = FakeDevice(str(board), name, TOKEN)
                        n.caps = [c for c in n.caps if c["kind"] != "sim.control"]
                        if not keep_snapshot:
                            n.caps = [dict(c, methods=[m for m in c["methods"] if m != "snapshot"]) for c in n.caps]
                        await n.connect("127.0.0.1", env.hub.port)
                        env.nodes[name] = n
                        await env.settle()
                        events, tasks = [], []

                        def emit(ev, n=n):
                            events.append(ev["step"])
                            if ev["step"] == "press":
                                tasks.append(asyncio.ensure_future(n.inject("key_ok", "click")))
                        res = await ad.check_device(env.tool, name, emit, online_s=5, show_s=20, button_s=5)
                        await asyncio.gather(*tasks)
                        self.assertEqual(events, ["online", "online_ok", "show", "show_ok", "press", "press_ok", "done"], name)
                        self.assertEqual(res["screen"]["read_back"], keep_snapshot)
                        self.assertEqual(res["screen"]["png"][:4], b"\x89PNG")
                        self.assertEqual(res["button"]["cap"], "key_ok")
                        said = ad.progress_text({"step": "show_ok", "read_back": res["screen"]["read_back"]}, "en")
                        self.assertEqual("read back from the device" in said, keep_snapshot, said)
        run(go())


class Finish(Base):
    def test_a_device_nobody_added_becomes_one_of_my_devices_with_its_name(self):
        async def go():
            async with DevEnv() as env:
                await physical(env, "metal-1")
                hub = ad.HubCalls(env.tool)
                d = await env.device("metal-1")
                self.assertEqual((d["added"], d["kind"]), (False, "unknown"))
                dev = await ad.finish(hub, "metal-1", "Desk frame")
                self.assertEqual((dev["added"], dev["kind"], dev["label"]), (True, "device", "Desk frame"))
                self.assertEqual((await env.device("metal-1"))["label"], "Desk frame")
                await env.add_node("s1", MONO)                                    # a simulated device is added already: only the name is set
                dev = await ad.finish(hub, "s1", None)
                self.assertEqual((dev["added"], dev["kind"]), (True, "sim"))
                with self.assertRaises(ad.AddError) as cm:
                    await ad.finish(hub, "ghost")
                self.assertEqual(cm.exception.code, "no_such_device")
                await physical(env, "metal-2")
                with self.assertRaises(ad.AddError) as cm:
                    await ad.finish(hub, "metal-2", "desk frame")                  # the name is taken (case does not matter)
                self.assertEqual(cm.exception.code, "label_taken")
                self.assertTrue((await env.device("metal-2"))["added"])            # it was added all the same
        run(go())

    def test_a_hub_without_my_devices_says_it_is_not_the_live_hub(self):
        # the simulated Hub of `weave ui` has no hub.devices: HubCalls turns that into a plain code
        class Fake:
            hub_id = 1

            async def rpc(self, *a, **k):
                from hub.client import RpcError
                raise RpcError("no_such_capability: devices")
        with self.assertRaises(ad.AddError) as cm:
            run(ad.HubCalls(Fake()).listing())
        self.assertEqual(cm.exception.code, "not_live")


class Words(unittest.TestCase):
    def test_every_error_code_and_progress_step_has_words_in_both_languages(self):
        import re
        src = (ROOT / "cli" / "adddevice.py").read_text(encoding="utf-8")
        codes = set(re.findall(r'AddError\("(\w+)"', src)) | {"not_live", "name_taken", "bad_node_name", "busy", "job_gone", "bad_request", "other"}
        for lang in i18n.LANGS:
            cat = i18n.catalog(lang)
            for code in codes:
                self.assertIn("dev.add.err." + code, cat, (lang, code))
            for step in ("pair", "build", "backup", "backup_ok", "flash", "flash_ok", "online", "online_ok", "show", "open", "show_ok", "press", "press_ok", "skip_screen", "skip_button", "done"):
                self.assertNotEqual(ad.progress_text({"step": step, "name": "n", "path": "p"}, lang), step)
        e = ad.AddError("flash_failed", detail="boom", backup="/b.bin")
        self.assertIn("/b.bin", ad.sentence(e, "en"))
        self.assertIn("weave device restore", ad.sentence(e, "zh-TW"))
        self.assertEqual(ad.sentence(ad.AddError("nonsense"), "en"), i18n.t("dev.add.err.other", "en"))


class CliAdd(Base):
    def args(self, **kw):
        base = dict(model=EPAPER, id=None, label=None, existing=None, pair=False, usb=False, port=None, wifi_ssid=None, wifi_password_env=None,
                    no_check=False, execute=False, wait=5, json=False)
        base.update(kw)
        return mock.Mock(**base)

    async def add(self, env, lang="en", flasher=None, **kw):
        out = tempfile.mkdtemp(prefix="ew-addcli-", dir="/var/tmp")
        self.addCleanup(__import__("shutil").rmtree, out, True)
        rep = report.Report("device add", False)
        self.addCleanup(lambda: rep.log_path.unlink() if rep.log_path.exists() else None)

        async def connect():
            c = Client("cli-add", "cli", [], TOKEN)
            await c.connect("127.0.0.1", env.hub.port)
            await c.watch_directory()
            return c
        with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": lang}), mock.patch("sys.stdout", io.StringIO()):
            await ad.cli_add(self.args(**kw), rep, connect, flasher=flasher, out_dir=out)
        return rep, Path(out)

    def test_existing_device_is_checked_then_added(self):
        async def go():
            async with DevEnv() as env:
                n = await physical(env, "metal-1")
                press = [c["id"] for c in n.caps if c["kind"] == "input.button"][0]
                async def keep_pressing():
                    # a person presses until the check takes it: a press before the check listens is dropped on purpose
                    # (wait_press), so a single press after a fixed delay races the test screen on a loaded machine
                    while True:
                        await asyncio.sleep(0.3)
                        await n.inject(press, "click")
                task = asyncio.ensure_future(keep_pressing())
                try:
                    rep, out = await self.add(env, existing="metal-1", label="Desk frame")
                finally:
                    task.cancel()
                self.assertTrue(rep.ok, rep.summary)
                text = "\n".join(rep.summary)
                for want in ("Step 1 of 3: Choose a model", "Step 2 of 3: Connect", "Step 3 of 3: Check", "metal-1 is connected.", "The test screen was read back",
                             "Press a button on the device now.", "The button press arrived.", "metal-1 is in my devices now."):
                    self.assertIn(want, text)
                self.assertEqual(rep.data["device"]["label"], "Desk frame")
                self.assertEqual((out / "add-metal-1-test-screen.png").read_bytes()[:4], b"\x89PNG")
                self.assertTrue((await env.device("metal-1"))["added"])
        run(go())

    def test_a_failed_check_adds_nothing_and_says_what_to_do_in_traditional_chinese(self):
        async def go():
            async with DevEnv() as env:
                await physical(env, "metal-1")
                rep, out = await self.add(env, lang="zh-TW", existing="metal-1", wait=1)
                self.assertFalse(rep.ok)
                text = "\n".join(rep.summary)
                self.assertIn("1 秒內沒有收到按鈕", text)
                self.assertIn("metal-1 沒有加入。", text)
                self.assertEqual(rep.data["code"], "no_button")
                self.assertFalse((await env.device("metal-1"))["added"])
        run(go())

    def test_wrong_model_unknown_device_and_missing_choice(self):
        async def go():
            async with DevEnv() as env:
                await physical(env, "metal-1")
                rep, _ = await self.add(env, existing="metal-1", model=C6)
                self.assertEqual(rep.data["code"], "model_mismatch")
                self.assertIn("This device says it is a %s, not a %s." % (EPAPER, C6), "\n".join(rep.summary))
                rep, _ = await self.add(env, existing="ghost")
                self.assertEqual(rep.data["code"], "no_such_device")
                rep, _ = await self.add(env, model="no-such-model", existing="metal-1")
                self.assertEqual(rep.data["code"], "no_such_model")
                rep, _ = await self.add(env)
                self.assertFalse(rep.ok)
                self.assertIn("Choose how to connect", rep.summary[0])
                self.assertFalse((await env.device("metal-1"))["added"])
        run(go())

    def test_pair_prints_the_settings_once(self):
        async def go():
            async with DevEnv() as env:
                rep, _ = await self.add(env, pair=True, id="frame-9", no_check=True)
                text = "\n".join(rep.summary)
                self.assertIn("Pairing key made for frame-9.", text)
                self.assertEqual(len([l for l in rep.summary if l.startswith("  key: ") and len(l) == len("  key: ") + 64]), 1)
                self.assertIn("The key is shown only now", text)
                self.assertIn("does not listen on your network", text)             # this test Hub has no network listener
                self.assertEqual(list(load_pairing(env.state_path)), ["frame-9"])
        run(go())

    def test_usb_without_execute_is_only_a_plan_and_creates_nothing(self):
        async def go():
            async with DevEnv() as env:
                f = FakeFlasher()
                rep, _ = await self.add(env, usb=True, id="frame-8", flasher=f)
                text = "\n".join(rep.summary)
                self.assertIn("Plan (nothing was written; add --execute to do it):", text)
                self.assertIn("1. Build the firmware with this device's key", text)
                self.assertIn("2. Read the factory firmware, check it against the device and save it", text)
                self.assertIn("3. Write the platform's firmware (only after the backup is saved and checked)", text)
                self.assertEqual((f.calls, load_pairing(env.state_path), rep.data["executed"]), ([], {}, False))
                rep, _ = await self.add(env, usb=True, id="frame-8", model="sim-mono-128x64", flasher=f)
                self.assertEqual(rep.data["code"], "usb_unsupported")
        run(go())

    def test_usb_with_execute_needs_the_wifi_password_from_the_environment(self):
        async def go():
            async with DevEnv() as env:
                rep, _ = await self.add(env, usb=True, id="frame-8", execute=True, wifi_ssid="w", flasher=FakeFlasher())
                self.assertIn("--wifi-password-env", "\n".join(rep.summary))
                with mock.patch.dict(os.environ, {"EW_TEST_WIFI": "secret"}):
                    rep, _ = await self.add(env, usb=True, id="frame-8", execute=True, wifi_ssid="w", wifi_password_env="EW_TEST_WIFI", flasher=FakeFlasher())
                self.assertEqual(rep.data["code"], "no_lan")                         # this Hub is not on the network: stops before writing anything
        run(go())


if __name__ == "__main__":
    unittest.main()
