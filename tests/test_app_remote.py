"""APP-REMOTE end to end: an app that runs on a device uses the Hub's capabilities (SPEC-METALIO 4.1-2, 4.1-3). The device is the firmware's own system layer on a real session with a real Hub
(tests/support_remote.py): the app binds through `hub.bind`, calls `hub.apps` (catalog, install to the card and to the internal storage, remove), subscribes to another node's data point, is refused
by the Hub when its owner said no, goes offline when the Hub is gone and finds its capabilities again when the Hub is back."""
import unittest

import contract
from hub import binding
from hub.directory import CapRef
from tests.support_deploy import EPAPER
from tests.support_remote import RemoteEnv, count, last

SD, INTERNAL = 1, 2


def run(coro):
    import asyncio
    return asyncio.run(asyncio.wait_for(coro, 150))


def device_apps(h):
    return {a["id"]: a for a in [e for e in h.cmd("apps") if e["event"] == "apps"][0]["apps"]}


class Contract(unittest.TestCase):
    def test_binding_is_a_hub_capability_and_a_request_names_its_app(self):
        c = contract.load()
        self.assertEqual(sorted(c["capabilities"]["hub.bind"]["methods"]), ["bind", "release"])
        self.assertEqual(sorted(c["types"]["AppIdentity"]), ["contract_version", "id", "version"])
        self.assertEqual(c["types"]["RpcRequest"]["app"], "AppIdentity?")             # optional: nodes and Hub apps send requests without one

    def test_an_old_request_without_an_app_is_still_valid(self):
        ck = contract.checker()
        req = ck.check("RpcRequest", {"id": 1, "to": 2, "cap": "screen", "method": "show", "args": {}})
        self.assertNotIn("app", req)
        req = ck.check("RpcRequest", {"id": 1, "to": 2, "cap": "apps", "method": "catalog", "args": {}, "app": {"id": "x", "version": "1", "contract_version": 0}})
        self.assertEqual(req["app"]["id"], "x")


class TheRule(unittest.TestCase):
    """hub/binding.py: the one rule, used by the apps on the Hub and by the apps on the devices."""

    def refs(self):
        mk = lambda nid, name, cid: CapRef(nid, name, "b", {"id": cid, "kind": "display.scene", "spec": {}, "data": {}, "methods": []})
        return [mk(30, "c", "screen"), mk(10, "a", "screen"), mk(20, "b", "s1"), mk(20, "b", "s0")]

    def test_the_lowest_node_id_wins_without_a_preference(self):
        self.assertEqual([(c.node_name, c.id) for c in binding.order(self.refs())], [("a", "screen"), ("b", "s0"), ("b", "s1"), ("c", "screen")])

    def test_the_node_the_app_runs_on_comes_first(self):
        order = binding.order(self.refs(), prefer=30)
        self.assertEqual([(c.node_name, c.id) for c in order][0], ("c", "screen"))
        chosen, multiple = binding.pick(order, {"count": "one"})
        self.assertEqual(([c.node_name for c in chosen], multiple), (["c"], True))
        chosen, multiple = binding.pick(order, {"count": "all"})
        self.assertEqual((len(chosen), multiple), (4, False))                          # `all` means the same on both ends: everything of the pool


class TheCheck(unittest.TestCase):
    """The Hub's per-app permission point (hub/devbind.py): what the owner answered on the device decides, per class; reading data needs no answer."""

    def setUp(self):
        import tempfile
        from hub.control import HubControl
        from hub.devbind import Bound
        from hub.hub import Hub
        from hub.trace import Trace
        self.tmp = tempfile.mkdtemp(dir="/var/tmp")
        self.hub = Hub("t", trace=Trace())
        self.control = HubControl(self.hub, self.tmp)
        self.Bound = Bound

        class Ep:
            node_id, name = 7, "pda"
        self.ep = Ep()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def bind(self, **perms):
        self.hub.devbind.bound[7] = self.Bound({"id": "app1", "version": "1", "contract_version": 0}, perms, "pda")

    def check(self, category, app="app1"):
        return self.hub.devbind.check(self.ep, {"id": app, "version": "1", "contract_version": 0}, category, "x.y", "m")

    def test_auto_ask_and_deny_per_class(self):
        self.bind(control="auto", net="deny")
        self.assertIsNone(self.check("control"))
        self.assertTrue(self.check("network").startswith("denied:"))
        self.bind(control="ask")
        self.assertTrue(self.check("control").startswith("ask:"))
        self.bind()
        self.assertTrue(self.check("control").startswith("ask:"))                         # nothing reported: the default is 先問我

    def test_reading_data_needs_no_answer(self):
        self.bind(control="deny", net="deny")
        self.assertIsNone(self.check("read"))

    def test_an_unbound_node_or_another_app_is_not_bound(self):
        self.assertTrue(self.check("read").startswith("not_bound:"))
        self.bind(control="auto")
        self.assertTrue(self.check("control", app="app2").startswith("not_bound:"))
        self.assertIsNone(self.check("control"))
        self.hub.devbind.node_down(self.ep)                                               # the node is gone: so is the record
        self.assertTrue(self.check("control").startswith("not_bound:"))


class OnTheDevice(unittest.TestCase):
    def test_an_app_binds_calls_hub_apps_and_installs_to_the_card_and_the_internal_storage(self):
        async def go():
            async with RemoteEnv() as env:
                env.commit_app("notes", "1.0")
                h = await env.add_device()
                await env.start_app("t_hubapps", "hubapps started")
                line = last(h, "hubapps started")
                self.assertIn("online=true node=hub id=apps kind=hub.apps", line)           # bound by the Hub, to what the Hub itself lends

                bound = env.hub.devbind.bound[env.device_id]                                  # who the app is: id, version, contract version
                self.assertEqual((bound.id, bound.version, bound.contract_version), ("t_hubapps", "1.2", contract.load()["version"]))
                self.assertEqual(bound.perms["control"], "ask")                               # a card/Hub app starts with 先問我

                await env.tap(100)                                                            # catalog: the owner has not answered yet
                await h.pump(lambda: count(h, "catalog ok=") == 1)
                self.assertIn("catalog ok=false", last(h, "catalog ok="))
                self.assertIn("error=ask:", last(h, "catalog ok="))
                await env.answer_the_question(True, "t_hubapps", "hubapps started")           # 允許: the app starts again and binds again, with the answer
                self.assertEqual(env.hub.devbind.bound[env.device_id].perms["control"], "auto")

                await env.tap(100)
                await h.pump(lambda: count(h, "catalog ok=") == 2)
                line = last(h, "catalog ok=")
                self.assertIn("catalog ok=true", line)                                        # the same shape as a local answer: a result table with ok
                self.assertIn("n=1 first=notes", line)

                await env.tap(200)                                                            # install, default target: the card
                await h.pump(lambda: count(h, "install-sd ok=") == 1)
                self.assertIn("install-sd ok=true", last(h, "install-sd ok="))
                self.assertIn("store=sd fallback=false", last(h, "install-sd ok="))
                self.assertEqual(device_apps(h)["notes"]["src"], SD)                          # the device really has it, put there by the Hub through the device's own sys.install
                self.assertEqual(env.device_apps()["notes"]["store"], "sd")

                await env.tap(350)                                                            # install to the internal storage
                await h.pump(lambda: count(h, "install-internal ok=") == 1)
                self.assertIn("install-internal ok=true", last(h, "install-internal ok="))
                self.assertIn("store=internal", last(h, "install-internal ok="))
                self.assertEqual(device_apps(h)["notes"]["src"], INTERNAL)
                self.assertEqual(h.info()["fg_id"], "t_hubapps")                               # the app that asked is not the one that changed: it keeps running

                await env.tap(500)                                                            # remove
                await h.pump(lambda: count(h, "remove ok=") == 1)
                self.assertIn("remove ok=true", last(h, "remove ok="))
                self.assertNotIn("notes", device_apps(h))
                self.assertEqual(h.info()["failures"], 0)
        run(go())

    def test_the_hub_refuses_an_app_its_owner_did_not_allow(self):
        async def go():
            async with RemoteEnv() as env:
                env.commit_app("notes", "1.0")
                h = await env.add_device()
                await env.start_app("t_hubapps", "hubapps started")
                await env.tap(100)
                await h.pump(lambda: count(h, "catalog ok=") == 1)
                await env.answer_the_question(False, "t_hubapps", "hubapps started")          # 不允許
                self.assertEqual(env.hub.devbind.bound[env.device_id].perms["control"], "deny")
                await env.tap(100)
                await h.pump(lambda: count(h, "catalog ok=") == 2)
                line = last(h, "catalog ok=")
                self.assertIn("catalog ok=false", line)
                self.assertIn("error=denied:", line)                                           # the answer comes from the Hub, the check is the Hub's
                self.assertTrue(env.hub.trace.find("perm", subject="app:t_hubapps@pda", decision="deny"))
                await env.tap(200)                                                             # nothing was installed
                await h.pump(lambda: count(h, "install-sd ok=") == 1)
                self.assertIn("error=denied:", last(h, "install-sd ok="))
                self.assertNotIn("notes", device_apps(h))
                self.assertEqual(h.info()["fg_id"], "t_hubapps")                               # a refusal is an answer, not a crash
        run(go())

    def test_the_device_own_provider_comes_first(self):
        async def go():
            async with RemoteEnv() as env:
                await env.add_node("other", board=EPAPER)                                      # a second screen in the pool, with a lower node id than the device
                h = await env.add_device()
                await env.start_app("t_hubapps", "hubapps started")
                bind = [e for e in env.hub.trace.find("bind", need="screen") if e.get("app") == "t_hubapps@pda"][-1]
                self.assertEqual(bind["bound"], ["pda/screen"])                                # the device's own screen
                self.assertTrue(bind["multiple_candidates"])
                self.assertEqual(h.info()["failures"], 0)
        run(go())

    def test_another_nodes_data_point_reaches_the_app(self):
        async def go():
            async with RemoteEnv() as env:
                thermo = await env.add_node("thermo", board=EPAPER)
                h = await env.add_device()
                await env.start_app("t_hubsub", "hubsub node=")
                self.assertIn("hubsub node=thermo id=temp online=true", last(h, "hubsub node="))      # the pool's temperature, not a local one
                await thermo.inject("temp", 21.5)
                await h.pump(lambda: count(h, "hubsub value=21.5") >= 1)
                await thermo.inject("temp", 23.0)
                await h.pump(lambda: count(h, "hubsub value=23.0") >= 1)
                await h.acmd("key left click")                                                 # home: the app stops, its subscription goes with it
                await env.wait_for(lambda: not [k for k in env.hub.broker.subs if k[0] == env.device_id])
                await thermo.inject("temp", 30.0)
                await h.acmd("step 100")
                self.assertEqual(count(h, "hubsub value=30.0"), 0)
                self.assertEqual(h.info()["failures"], 0)
        run(go())

    def test_the_hub_gone_makes_the_capability_offline_and_it_comes_back(self):
        async def go():
            async with RemoteEnv() as env:
                env.commit_app("notes", "1.0")
                h = await env.add_device()
                await env.start_app("t_hubapps", "hubapps started")
                await env.tap(100)
                await h.pump(lambda: count(h, "catalog ok=") == 1)
                await env.answer_the_question(True, "t_hubapps", "hubapps started")
                await env.tap(100)
                await h.pump(lambda: count(h, "catalog ok=true") == 1)

                bound_before = len(env.hub.trace.find("app_bound", app="t_hubapps"))
                await env.cut_the_hub()
                await h.pump(lambda: count(h, "hubapps link online=false") == 1)               # the app is told, it does not have to poll
                self.assertEqual(h.info()["fg_id"], "t_hubapps")                               # and it is still running
                await env.tap(100)
                await h.pump(lambda: count(h, "catalog ok=") == 3)
                self.assertIn("catalog ok=false", last(h, "catalog ok="))
                self.assertIn("error=offline", last(h, "catalog ok="))                         # the same shape as every other refusal: ok=false and an error, no crash

                await env.bring_back_the_hub()
                await h.pump(lambda: count(h, "hubapps link online=true") == 1)                # the reconnect event
                self.assertEqual(len(env.hub.trace.find("app_bound", app="t_hubapps")), bound_before + 1)    # the device bound its app again (the Hub had forgotten it)
                self.assertEqual(env.hub.devbind.bound[env.device_id].perms["control"], "auto")
                await env.tap(100)
                await h.pump(lambda: count(h, "catalog ok=") == 4)
                self.assertIn("catalog ok=true", last(h, "catalog ok="))                       # the same handle works again
                self.assertEqual(h.info()["failures"], 0)
        run(go())


if __name__ == "__main__":
    unittest.main()
