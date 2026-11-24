"""APP-3 end to end: the Hub pushes an app that is not built in to a device (the SD card and the internal storage), the device verifies and swaps it in, the app opens, is updated, rolled back
and removed, and the Hub's record always says what the device reported. The device is the firmware's own system layer behind a simulated node (tests/support_install.py)."""
import unittest

import contract
from tests.support import ROOT
from tests.support_apps import make_app, place
from tests.support_deploy import EPAPER, ProdEnv
from tests.support_install import InstallEnv

SD, INTERNAL, BUILTIN = 1, 2, 0


def run(coro):
    import asyncio
    return asyncio.run(asyncio.wait_for(coro, 120))


def conforms(case, method, result):
    spec = contract.load()["capabilities"]["hub.apps"]["methods"][method]["result"]
    case.assertEqual(set(result) - set(spec), set(), "%s answers with fields the contract does not list" % method)
    for k, t in spec.items():
        if not t.endswith("?"):
            case.assertIn(k, result, "%s misses %s" % (method, k))


def device_list(h):
    return {a["id"]: a for a in [e for e in h.cmd("apps") if e["event"] == "apps"][0]["apps"]}


class Contract(unittest.TestCase):
    def test_hub_apps_and_sys_install_are_contract_capabilities(self):
        c = contract.load()["capabilities"]
        self.assertEqual(sorted(c["hub.apps"]["methods"]), ["catalog", "install", "installed", "remove", "rollback"])
        self.assertEqual(sorted(c["sys.install"]["methods"]), ["abort", "begin", "chunk", "commit", "list", "remove", "rollback", "status"])
        self.assertTrue(c["sys.apps"]["local"] and c["sys.app"]["local"] and not c["sys.install"].get("local"))


class EveryStep(unittest.TestCase):
    """install, open, update, roll back, remove: once to the SD card and once to the internal storage."""

    def lifecycle(self, target, store_src):
        async def go():
            async with InstallEnv() as env:
                h = await env.add_pda()
                env.commit_app("notes", "1.0", label="ONE")
                cat = await env.apps("catalog", node="pda")
                conforms(self, "catalog", cat)
                row = next(a for a in cat["apps"] if a["id"] == "notes")
                self.assertEqual((row["state"], row["version"], row["fits"]), ("none", "1.0", True))
                self.assertNotIn("home", [a["id"] for a in cat["apps"]])                         # built-in apps are not offered

                r = await env.apps("install", node="pda", app="notes", target=target)
                conforms(self, "install", r)
                self.assertTrue(r["ok"], r)
                v1 = r["installed"]
                self.assertEqual((v1["store"], v1["version"], v1["fallback"]), (target, "1.0", False))
                self.assertEqual(device_list(h)["notes"]["src"], store_src)                       # the device really has it
                self.assertEqual(env.device_apps()["notes"]["rev"], v1["rev"])                    # and the Hub's record is what the device reported
                self.assertEqual(env.device_apps()["notes"]["source"], "hub")
                h.cmd("launch notes")
                self.assertTrue(h.log_has("hello notes v1.0 from %s ONE" % target), h.logs)       # the app uses only the documented API: weave, sys.app, display, raster.text

                cat = await env.apps("catalog", node="pda")
                self.assertEqual(next(a for a in cat["apps"] if a["id"] == "notes")["state"], "installed")

                env.commit_app("notes", "2.0", label="TWO")
                cat = await env.apps("catalog", node="pda")
                self.assertEqual(next(a for a in cat["apps"] if a["id"] == "notes")["state"], "update")
                r = await env.apps("install", node="pda", app="notes", target=target)             # an update is the same call
                self.assertTrue(r["ok"], r)
                v2 = r["installed"]
                self.assertEqual((v2["version"], v2["prev"]), ("2.0", True))
                self.assertNotEqual(v2["rev"], v1["rev"])
                h.cmd("launch notes")
                self.assertTrue(h.log_has("hello notes v2.0 from %s TWO" % target), h.logs)
                self.assertEqual(h.info()["fg_id"], "notes")

                r = await env.apps("rollback", node="pda", app="notes")
                conforms(self, "rollback", r)
                self.assertTrue(r["ok"], r)
                self.assertEqual((r["installed"]["version"], r["installed"]["rev"]), ("1.0", v1["rev"]))
                self.assertEqual(env.device_apps()["notes"]["rev"], v1["rev"])
                h.cmd("launch notes")
                self.assertTrue(h.log_has("hello notes v1.0 from %s ONE" % target), h.logs)

                r = await env.apps("remove", node="pda", app="notes")
                conforms(self, "remove", r)
                self.assertTrue(r["ok"], r)
                self.assertNotIn("notes", device_list(h))
                self.assertNotIn("notes", env.device_apps())
                root = h.sd_dir if target == "sd" else h.internal_dir
                self.assertEqual([p.name for p in (root / "apps").iterdir()], [])                  # not a file left, not even .prev
                cat = await env.apps("catalog", node="pda")
                self.assertEqual(next(a for a in cat["apps"] if a["id"] == "notes")["state"], "none")
        run(go())

    def test_to_the_sd_card(self):
        self.lifecycle("sd", SD)

    def test_to_the_internal_storage(self):
        self.lifecycle("internal", INTERNAL)

    def test_the_default_is_the_sd_card(self):
        async def go():
            async with InstallEnv() as env:
                h = await env.add_pda()
                env.commit_app("notes", "1.0")
                r = await env.apps("install", node="pda", app="notes")
                self.assertEqual(r["installed"]["store"], "sd")
                self.assertEqual(device_list(h)["notes"]["src"], SD)
        run(go())

    def test_without_the_card_the_install_goes_to_the_internal_storage_and_says_so(self):
        async def go():
            async with InstallEnv() as env:
                h = await env.add_pda()
                env.commit_app("notes", "1.0")
                h.cmd("sd off")
                r = await env.apps("install", node="pda", app="notes")
                self.assertTrue(r["ok"], r)
                self.assertEqual((r["installed"]["store"], r["installed"]["fallback"]), ("internal", True))
                self.assertIn("internal storage", r["message"])
                self.assertEqual(device_list(h)["notes"]["src"], INTERNAL)
        run(go())

    def test_an_example_app_of_the_platform_installs_and_opens(self):
        async def go():
            async with InstallEnv(repo=ROOT, host_args=("--net",)) as env:
                h = await env.add_pda()
                cat = await env.apps("catalog", node="pda")
                brief = next(a for a in cat["apps"] if a["id"] == "metalio-brief")
                self.assertEqual((brief["source"], brief["permissions"]), ("example", ["net", "notify"]))
                self.assertNotIn("comfort", [a["id"] for a in cat["apps"]])                      # it needs a temperature sensor this device cannot lend
                r = await env.apps("install", node="pda", app="metalio-brief", permissions={"net": "auto", "notify": "auto"})
                self.assertTrue(r["ok"], r)
                h.cmd("http_set http://example.org/brief.txt 200 one\\ntwo\\nthree")
                h.cmd("launch metalio-brief")
                self.assertEqual(h.info()["fg_id"], "metalio-brief")                             # the chosen permissions were applied: no question page
                self.assertEqual(h.info()["failures"], 0)
                self.assertTrue(any(e["event"] == "http" for e in h.events))
        run(go())


class Permissions(unittest.TestCase):
    def test_an_app_that_uses_the_network_asks_for_an_answer_before_it_is_installed(self):
        async def go():
            async with InstallEnv(repo=ROOT, host_args=("--net",)) as env:
                h = await env.add_pda()
                r = await env.apps("install", node="pda", app="metalio-brief")
                self.assertFalse(r["ok"])
                self.assertEqual((r["code"], r["needs_confirm"]), ("needs_confirm", ["net", "notify"]))
                self.assertNotIn("metalio-brief", device_list(h))                                 # nothing was pushed
                self.assertEqual(env.bridge.calls.count("begin"), 0)
                r = await env.apps("install", node="pda", app="metalio-brief", confirm=["net", "notify"])
                self.assertTrue(r["ok"], r)                                                       # confirming means: leave them at the default (ask on the device)
                h.cmd("launch metalio-brief")
                self.assertEqual(h.info()["fg_id"], "ask")
                r = await env.apps("install", node="pda", app="metalio-brief")                    # asked once for this app on this device
                self.assertTrue(r["ok"], r)
        run(go())

    def test_bad_permission_choices_are_refused(self):
        async def go():
            async with InstallEnv(repo=ROOT) as env:
                await env.add_pda()
                r = await env.apps("install", node="pda", app="metalio-brief", permissions={"net": "maybe"})
                self.assertEqual(r["code"], "bad_permissions")
                r = await env.apps("install", node="pda", app="metalio-brief", permissions={"camera": "auto"})
                self.assertEqual(r["code"], "bad_permissions")
        run(go())


class Refusals(unittest.TestCase):
    def test_an_unknown_or_offline_device_and_a_device_without_an_installer(self):
        async def go():
            async with InstallEnv() as env:
                await env.add_pda()
                await env.add_node("panel", board=EPAPER)
                env.commit_app("notes", "1.0")
                self.assertEqual((await env.apps("install", node="ghost", app="notes"))["code"], "no_such_device")
                self.assertEqual((await env.apps("install", node="panel", app="notes"))["code"], "not_supported")
                self.assertEqual((await env.apps("catalog", node="panel"))["code"], "not_supported")
                await env.nodes["pda"].close()
                await env.settle()
                r = await env.apps("install", node="pda", app="notes")
                self.assertEqual(r["code"], "offline")
        run(go())

    def test_an_app_that_does_not_exist_or_does_not_fit(self):
        async def go():
            async with InstallEnv() as env:
                await env.add_pda()
                env.commit_app("notes", "1.0")
                self.assertEqual((await env.apps("install", node="pda", app="nothing"))["code"], "no_such_app")
                self.assertEqual((await env.apps("install", node="pda", app="notes", version="deadbeef"))["code"], "bad_version")
                self.assertEqual((await env.apps("install", node="pda", app="notes", target="cloud"))["code"], "bad_target")
                env.repo.commit("lonely", "x", toml='id = "lonely"\n[needs.s]\nkind = "display.scene"\n[needs.t]\nkind = "sense.temperature"\n', lua="")
                r = await env.apps("install", node="pda", app="lonely")
                self.assertEqual(r["code"], "does_not_fit")
                self.assertIn("sense.temperature", r["reasons"][0])
                self.assertNotIn("lonely", [a["id"] for a in (await env.apps("catalog", node="pda"))["apps"]])
        run(go())

    def test_an_app_the_packer_cannot_make_is_refused_with_the_reason(self):
        async def go():
            async with InstallEnv() as env:
                await env.add_pda()
                env.repo.commit("a" * 30, "x", toml='id = "%s"\n[needs.s]\nkind = "display.scene"\n' % ("a" * 30), lua="")
                r = await env.apps("install", node="pda", app="a" * 30)
                self.assertEqual(r["code"], "blocked")
                self.assertIn("27", r["message"])
        run(go())

    def test_a_damaged_transfer_changes_nothing_on_the_device_or_in_the_record(self):
        async def go():
            async with InstallEnv() as env:
                h = await env.add_pda()
                env.commit_app("notes", "1.0", label="ONE")
                r = await env.apps("install", node="pda", app="notes")
                self.assertTrue(r["ok"], r)
                rec_before = dict(env.device_apps()["notes"])
                env.commit_app("notes", "2.0", label="TWO")

                def flip(method, args):
                    if method == "chunk" and args["offset"] == 0:
                        args["data"] = bytes([args["data"][0] ^ 1]) + args["data"][1:]
                    return args
                env.bridge.damage = flip
                r = await env.apps("install", node="pda", app="notes")
                self.assertFalse(r["ok"])
                self.assertEqual(r["code"], "transfer_failed")
                self.assertIn("bad_sha", r["message"])
                env.bridge.damage = None
                self.assertEqual(device_list(h)["notes"]["version"], "1.0")
                self.assertEqual(env.device_apps()["notes"], rec_before)
                self.assertEqual([p.name for p in (h.sd_dir / "apps").iterdir()], ["notes"])      # no staging folder left behind
                h.cmd("launch notes")
                self.assertTrue(h.log_has("ONE"), h.logs)
                r = await env.apps("install", node="pda", app="notes")                            # the next try works
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["installed"]["version"], "2.0")
        run(go())

    def test_rollback_and_remove_say_why_they_cannot(self):
        async def go():
            async with InstallEnv() as env:
                await env.add_pda()
                env.commit_app("notes", "1.0")
                await env.apps("install", node="pda", app="notes")
                self.assertEqual((await env.apps("rollback", node="pda", app="notes"))["code"], "no_previous")
                self.assertEqual((await env.apps("remove", node="pda", app="about"))["code"], "system")
                self.assertEqual((await env.apps("remove", node="pda", app="ghost"))["code"], "not_installed")
        run(go())


class OneOwner(unittest.TestCase):
    """The Hub's record is the device's report, not the Hub's memory of what it sent."""

    def test_an_app_copied_to_the_card_by_hand_is_registered_and_one_taken_away_is_forgotten(self):
        async def go():
            async with InstallEnv() as env:
                h = await env.add_pda()
                env.commit_app("notes", "1.0")
                await env.apps("install", node="pda", app="notes")
                place(h.sd_dir, make_app(env.tmp + "/by-hand", "handmade", "0.3"))              # a person copies an app to the card (weave app pack does the same)
                h.cmd("storage_changed")
                r = await env.apps("installed", node="pda")
                conforms(self, "installed", r)
                by = {a["id"]: a for a in r["apps"]}
                self.assertEqual((by["handmade"]["source"], by["handmade"]["rev"], by["handmade"]["version"]), ("device", "", "0.3"))
                self.assertEqual(by["notes"]["source"], "hub")
                self.assertIn("home", r["builtin"])
                import shutil
                shutil.rmtree(h.sd_dir / "apps" / "handmade")                                    # and takes it away again
                h.cmd("storage_changed")
                r = await env.apps("installed", node="pda")
                self.assertEqual([a["id"] for a in r["apps"]], ["notes"])
                self.assertEqual(list(env.device_apps()), ["notes"])
        run(go())

    def test_an_app_that_the_device_changed_on_its_own_is_not_called_installed_by_the_hub(self):
        async def go():
            async with InstallEnv() as env:
                h = await env.add_pda()
                env.commit_app("notes", "1.0")
                await env.apps("install", node="pda", app="notes")
                import shutil
                shutil.rmtree(h.sd_dir / "apps" / "notes")                                       # someone replaces it with their own build
                place(h.sd_dir, make_app(env.tmp + "/by-hand", "notes", "1.0"), rev="")
                h.cmd("storage_changed")
                r = await env.apps("installed", node="pda")
                self.assertEqual(r["apps"][0]["source"], "device")                              # same name and version, but it is not what the Hub pushed
                cat = await env.apps("catalog", node="pda")
                self.assertEqual(next(a for a in cat["apps"] if a["id"] == "notes")["state"], "installed")     # the version text is the same
        run(go())

    def test_an_offline_device_shows_its_last_report_marked_stale(self):
        async def go():
            async with InstallEnv() as env:
                await env.add_pda()
                env.commit_app("notes", "1.0")
                await env.apps("install", node="pda", app="notes")
                await env.nodes["pda"].close()
                await env.settle()
                r = await env.apps("installed", node="pda")
                self.assertEqual((r["ok"], r["online"], r["stale"]), (True, False, True))
                self.assertEqual([a["id"] for a in r["apps"]], ["notes"])
                cat = await env.apps("catalog", node="pda")
                self.assertEqual((cat["online"], cat["stale"]), (False, True))
                self.assertEqual(next(a for a in cat["apps"] if a["id"] == "notes")["state"], "installed")
        run(go())

    def test_the_record_survives_a_hub_restart(self):
        async def go():
            async with InstallEnv() as env:
                await env.add_pda()
                env.commit_app("notes", "1.0")
                await env.apps("install", node="pda", app="notes")
                saved = dict(env.device_apps()["notes"])
                state = env.deployer.state.load()
                self.assertEqual(state["device_apps"]["pda"]["apps"]["notes"], saved)
        run(go())


if __name__ == "__main__":
    unittest.main()


class CommandLine(unittest.TestCase):
    """`weave app install|on|rollback|remove` against the live Hub: the same requests the store app sends."""

    def test_the_commands_do_the_whole_round(self):
        import asyncio
        import json
        import os
        import subprocess
        import tempfile
        from pathlib import Path

        from cli import hubfile
        from tests.support_deploy import TOKEN

        async def go():
            async with InstallEnv() as env:
                h = await env.add_pda()
                env.commit_app("notes", "1.0", label="ONE")
                with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                    hub_file = Path(d) / "hub.json"
                    hubfile.write({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN, "pid": os.getpid()}, hub_file)

                    async def weave(*args):
                        r = await asyncio.to_thread(subprocess.run, [str(ROOT / "bin" / "weave"), "app", *args, "--hub-file", str(hub_file), "--json"],
                                                    capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": d, "PYTHONDONTWRITEBYTECODE": "1"})
                        return r.returncode, json.loads(r.stdout or "{}")
                    rc, out = await weave("install", "notes", "--device", "pda", "--target", "internal")
                    self.assertEqual(rc, 0, out)
                    self.assertEqual(out["installed"]["store"], "internal")
                    self.assertEqual(device_list(h)["notes"]["src"], INTERNAL)
                    env.commit_app("notes", "2.0", label="TWO")
                    rc, out = await weave("install", "notes", "--device", "pda")
                    self.assertEqual((rc, out["installed"]["version"], out["installed"]["store"]), (0, "2.0", "sd"))      # moved to the card
                    rc, out = await weave("on", "--device", "pda")
                    self.assertEqual([a["id"] for a in out["apps"]], ["notes"])
                    rc, out = await weave("rollback", "notes", "--device", "pda")                                              # moved to the card: the old copy did not come along
                    self.assertEqual((rc, out["code"]), (1, "no_previous"))
                    env.commit_app("notes", "3.0", label="THREE")
                    rc, out = await weave("install", "notes", "--device", "pda")
                    self.assertEqual((rc, out["installed"]["version"], out["installed"]["prev"]), (0, "3.0", True))
                    rc, out = await weave("rollback", "notes", "--device", "pda")
                    self.assertEqual((rc, out["installed"]["version"]), (0, "2.0"))
                    rc, out = await weave("remove", "notes", "--device", "pda")
                    self.assertEqual(rc, 0)
                    rc, out = await weave("remove", "notes", "--device", "pda")
                    self.assertNotEqual(rc, 0)
                    self.assertEqual(out["code"], "not_installed")
        run(go())
