"""`requires_contract` in app.toml: the lowest contract_version an app works with (the same word and meaning as in plugin.toml). One rule (hub/deployplan.py `contract_gap`) for
every gate: reading an app (the Hub's own version), the check and the install of hub.deploy, the app host, and for an app that lives on a device the version the device declared too."""
import tempfile
import unittest
from pathlib import Path

import contract
from hub import apppack, msg
from hub import deployplan as P
from hub.apphost import AppError, AppHost, load_app
from hub.appinstall import AppInstaller
from hub.client import Client
from tests.support_apps import make_app as make_package_app
from tests.support_deploy import HOST, TOKEN, ProdEnv
from tests.test_apphost_unknown_optional import SCREEN, UNKNOWN, make_app
from tests.test_one_planner import run

HAVE = contract.version()
NEW = HAVE + 2
UNKNOWN_NEED = '[needs.cell]\nkind = "%s"\ncount = "one"\n' % UNKNOWN
TOML = 'id = "%s"\nrequires_contract = %d\n' + SCREEN


class Read(unittest.TestCase):
    def load(self, head, needs=SCREEN):
        with tempfile.TemporaryDirectory() as tmp:
            return load_app(make_app(tmp, 'id = "t"\n' + head + needs))

    def test_it_is_optional_and_a_minimum(self):
        self.assertEqual(self.load("")["requires_contract"], 0)
        for v in (0, 1, HAVE):
            self.assertEqual(self.load("requires_contract = %d\n" % v)["requires_contract"], v)

    def test_anything_but_a_non_negative_integer_is_an_error(self):
        for bad in ("-1", "true", "1.0", '"3"', "[1]"):
            with self.assertRaises(AppError, msg=bad) as cm:
                self.load("requires_contract = %s\n" % bad)
            self.assertIn("requires_contract", str(cm.exception))

    def test_an_older_hub_names_both_numbers(self):
        with self.assertRaises(AppError) as cm:
            self.load("requires_contract = %d\n" % NEW)
        self.assertIn("contract version %d" % NEW, str(cm.exception))
        self.assertIn("version %d" % HAVE, str(cm.exception).replace("contract version %d" % NEW, ""))

    def test_the_version_is_said_before_an_unknown_kind(self):
        with self.assertRaises(AppError) as cm:
            self.load("requires_contract = %d\n" % NEW, SCREEN + UNKNOWN_NEED)
        self.assertNotIn(UNKNOWN, str(cm.exception))
        self.assertIn(str(NEW), str(cm.exception))
        with self.assertRaises(AppError) as cm:                       # the version is fine: the kind is a mistake in the app
            self.load("requires_contract = %d\n" % HAVE, SCREEN + UNKNOWN_NEED)
        self.assertIn(UNKNOWN, str(cm.exception))

    def test_the_packager_reads_the_same_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            def app(name, version):
                d = make_package_app(tmp, name)
                (d / "app.toml").write_text("requires_contract = %d\n" % version + (d / "app.toml").read_text(encoding="utf-8"), encoding="utf-8")
                return d
            ok = app("ok", HAVE)
            self.assertIn("app.cbor", apppack.pack(ok))
            bad = app("bad", NEW)
            with self.assertRaises(apppack.PackError) as cm:
                apppack.pack(bad)
        self.assertEqual(str(cm.exception), msg.say(P.contract_gap(NEW, HAVE)))


class Rule(unittest.TestCase):
    def test_a_device_that_declared_nothing_is_version_0(self):
        spec = {"needs": {}, "requires_contract": 1}
        self.assertIn("version 0", P.verdict(spec, "pda", [], device_contract=0)["lacks"][0])
        self.assertNotIn("version", " ".join(P.verdict(spec, "pda", [], device_contract=1)["lacks"]))
        self.assertNotIn("version", " ".join(P.verdict({"needs": {}}, "pda", [], device_contract=0)["lacks"]))


class Gates(unittest.TestCase):
    def test_the_check_the_install_and_the_app_host_refuse(self):
        async def go():
            async with ProdEnv() as env:
                await env.add_node("e1")
                env.repo.show_app("late", "x", toml=TOML % ("late", NEW) + UNKNOWN_NEED)
                want = msg.say(P.contract_gap(NEW, HAVE))
                c = await env.call("check", app="late", nodes=["e1"])
                self.assertEqual((c["ok"], c["reasons"], c["message"]), (False, [want], want))
                r = await env.deploy("late", ["e1"])
                self.assertEqual((r["ok"], r["code"], r["reasons"]), (False, "blocked", [want]))
                self.assertNotIn("late", env.deployer.data["deployments"])
                zh = await env.call("check", app="late", nodes=["e1"], lang="zh-TW")
                self.assertIn("契約版本", zh["message"])
                with self.assertRaises(AppError) as cm:
                    AppHost(env.hub, env.repo.app_dir("late"))
                self.assertEqual(str(cm.exception), want)
                env.repo.show_app("fine", "x", toml=TOML % ("fine", HAVE))
                self.assertTrue((await env.deploy("fine", ["e1"]))["ok"])
        run(go())

    def test_an_app_on_a_device_needs_the_devices_version_too(self):
        async def go():
            async with ProdEnv() as env:
                store = AppInstaller(env.deployer)
                env.control.extensions["apps"] = store
                await env.add_node("host", HOST, sandbox=True)
                install = {"id": "install", "kind": "sys.install", "spec": {}, "data": {}, "methods": sorted(env.hub.c["capabilities"]["sys.install"]["methods"])}
                screen = next(c for c in (await env.add_node("e1")).caps if c["kind"] == "display.scene")
                pda = Client("pda", "x", [install, screen], TOKEN)
                self.assertGreater(HAVE, 1)
                pda.c = {**pda.c, "version": 1}                                    # firmware that was built with contract version 1
                await pda.connect("127.0.0.1", env.hub.port)
                env.extra_clients.append(pda)
                await env.settle()
                env.repo.show_app("newer", "x", toml=TOML % ("newer", HAVE))
                env.repo.show_app("older", "x", toml=TOML % ("older", 1))
                want = msg.say(P.contract_gap(HAVE, 1, "pda"))
                self.assertIn("pda", want)
                r = await store.m_install({"node": "pda", "app": "newer"})
                self.assertEqual((r["ok"], r["code"], r["reasons"][:1]), (False, "does_not_fit", [want]))
                async def silent(*a, **k):
                    raise RuntimeError("no answer")
                store._read_list = silent
                self.assertEqual([a["id"] for a in (await store.m_catalog({"node": "pda"}))["apps"]], ["older"])
                await pda.close()
                await env.settle()
                self.assertEqual(env.deployer.contract_of("pda"), 1)               # remembered while it is asleep or offline
                self.assertEqual(env.deployer.contract_of("never-seen"), 0)
        run(go())


if __name__ == "__main__":
    unittest.main()
