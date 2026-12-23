"""One rule for "can this app be put on this device": the workbench's check (hub/deploy.py), the device store's `fit` (hub/appinstall.py) and the launch (hub/devbind.py, the device's
`hub.bind`) ask the same function (hub/deployplan.py `verdict`), so for every app and every model they give the same answer (docs/design/app-portability.md, stage 0).

The apps are the examples of this repository, the folders of app repositories named in EDGEWEAVE_TEST_APP_REPOS (a path list; each folder holds one repository per app; read only) and a few
small apps written here that exercise `where` (min, max, has, equal) and the system layer. The models are every board the platform knows (its own, board packs, plugins). An app that needs the kinds of a plugin is read only when that plugin is loaded (EDGEWEAVE_PLUGINS);
otherwise it is left out of the comparison, and the test says how many it left out.
"""
import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import contract
from contract import boardlib
from hub import deployplan as P
from hub.appinstall import AppInstaller
from plugins import sources as plugin_sources
from tests.fake_device.node import FakeDevice
from tests.support import ROOT
from tests.support_deploy import HOST, ProdEnv, Repo

REPOS_ENV = "EDGEWEAVE_TEST_APP_REPOS"
LUA = 'local weave = require "weave"\nweave.log("hello")\n'
SCREEN = '[needs.screen]\nkind = "display.scene"\ncount = "all"\n'


def toml(app, needs):
    return 'id = "%s"\nsummary = "a test app"\n%s' % (app, needs)


SYNTHETIC = {
    "need-wide": toml("need-wide", '[needs.screen]\nkind = "display.scene"\ncount = "all"\n[needs.screen.where.width]\nmin = 700\n'),
    "need-short": toml("need-short", '[needs.screen]\nkind = "display.scene"\ncount = "all"\n[needs.screen.where.height]\nmax = 100\n'),
    "need-red": toml("need-red", '[needs.screen]\nkind = "display.scene"\ncount = "all"\n[needs.screen.where.palette]\nhas = "red"\n'),
    "need-boot-key": toml("need-boot-key", SCREEN + '[needs.key]\nkind = "input.button"\ncount = "one"\n[needs.key.where]\nlabel = "BOOT"\n'),
    "optional-key": toml("optional-key", SCREEN + '[needs.key]\nkind = "input.button"\ncount = "one"\noptional = true\n[needs.key.where]\nlabel = "NO SUCH KEY"\n'),
    "need-system-apps": toml("need-system-apps", SCREEN + '[needs.apps]\nkind = "sys.apps"\ncount = "one"\n'),
    "need-host-photos": toml("need-host-photos", SCREEN + '[needs.photos]\nkind = "photo.library"\ncount = "one"\n'),
    "need-nothing-here": toml("need-nothing-here", '[needs.led]\nkind = "actuator.led"\ncount = "one"\n'),
}


def models():
    """The ids of every model the platform knows (a model that an earlier folder shadows is counted once)."""
    return sorted({m["id"] for m in boardlib.list_models(plugin_sources.board_sources()) if not m["shadowed"]})


def board_caps(model):
    return FakeDevice(model, "probe", "t").caps


def kind_exists(model, kind):
    return any(c["kind"] == kind for c in board_caps(model))


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 900))


class Rig:
    """A Hub with the production wiring for the questions: the Deployer (the workbench), the store (hub.apps) and the device binder, and two nodes: the model under test and a host node."""

    def __init__(self, model, workspaces, layer=False):
        """`layer`: the device has a system layer that it told nobody of yet (it does not declare sys.install)."""
        self.model, self.workspaces, self.layer = model, workspaces, layer
        self.env = ProdEnv(repo=ROOT)

    async def __aenter__(self):
        await self.env.__aenter__()
        env = self.env
        env.deployer.sources = [plugin_sources.examples_source()] + [plugin_sources.workspace_source(w) for w in self.workspaces]
        self.store = AppInstaller(env.deployer)
        env.control.extensions["apps"] = self.store
        await env.add_node("dev", self.model)
        if self.model != HOST:
            await env.add_node("host", HOST, sandbox=True)
        return self

    async def __aexit__(self, *exc):
        await self.env.__aexit__(*exc)

    async def workbench(self, app):
        """What the workbench's check says about this app on `dev`: (fits, spec, reasons). None when the app cannot be read."""
        c = await self.env.call("check", app=app, nodes=["dev"], sim=False)
        view = next((n for n in c["nodes"] if n["name"] == "dev"), None)
        if view is None:                                                   # not a version that can be read here (no commit, a kind of a plugin that is not loaded)
            return None
        spec = self.env.deployer._spec(app, c["version"])
        return view["fits"] and not c["missing"], spec, view["reasons"] + [m["reason"] for m in c["missing"]]

    def model_has_layer(self):
        return kind_exists(self.model, "sys.install")

    def store_fit(self, spec):
        return self.store.fit(spec, "dev")

    def launch(self, spec):
        """What the device's `hub.bind` says when the app starts on `dev`: a device with a system layer (it declares sys.install) reports the providers of that layer as its own.
        One without reports nothing: it has no app host that could ask."""
        hub = self.env.hub
        ep = hub.registry[self.env.nodes["dev"].client.node_id].ep
        needs = [{"name": k, "kind": n["kind"], "count": n["count"], "optional": n["optional"], "where": n["where"]} for k, n in spec["needs"].items()]
        local = [k for k, c in contract.load()["capabilities"].items() if c.get("local")] if self.layer or self.model_has_layer() else []
        own = [{"id": "own-" + k, "kind": k} for k in local]
        r = hub.devbind.m_bind(ep, {"app": {"id": spec["id"], "version": "1", "contract_version": 1}, "needs": needs, "own": own, "perms": {}})
        return r["ok"], r["reasons"]


class OnePlannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="edgeweave-oneplanner-", dir="/var/tmp")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.mine = Repo(Path(cls.tmp) / "ws")
        for app, text in SYNTHETIC.items():
            cls.mine.commit(app, app, toml=text, lua=LUA)
        cls.workspaces = [cls.mine.root] + [Path(p) for p in os.environ.get(REPOS_ENV, "").split(os.pathsep) if p and Path(p).is_dir()]
        cls.models = models()

    def apps(self):
        out = []
        for src in [plugin_sources.examples_source()] + [plugin_sources.workspace_source(w) for w in self.workspaces]:
            out += [row["id"] for row in src.list_apps()]
        return sorted(set(out))

    def test_every_app_on_every_model_gets_the_same_answer_from_the_workbench_the_store_and_the_launch(self):
        async def go():
            asked, answers, left_out = 0, [], set()
            for model in self.models:
                async with Rig(model, self.workspaces) as rig:
                    for app in self.apps():
                        wb = await rig.workbench(app)
                        if wb is None:
                            left_out.add(app)
                            continue
                        fits, spec, _ = wb
                        store = rig.store_fit(spec)["fits"]
                        launch = rig.launch(spec)[0]
                        self.assertEqual((fits, store, launch), (fits,) * 3, "%s on %s: workbench %s, store %s, launch %s" % (app, model, fits, store, launch))
                        asked += 1
                        answers.append(fits)
            return asked, answers, left_out
        asked, answers, left_out = run(go())
        self.assertGreaterEqual(asked, len(self.models) * (3 + len(SYNTHETIC)))                        # the examples and the apps written here are always compared
        self.assertTrue(any(answers) and not all(answers), "a comparison where every answer is the same proves nothing")
        print("one planner: %d apps x %d models = %d questions, three routes each; left out (cannot be read here): %s"
              % (asked // len(self.models), len(self.models), asked, sorted(left_out) or "none"))

    def test_the_store_counts_what_the_device_reported_as_its_own(self):
        """The microphone of a board whose system layer records for its own apps is not declared to the Hub (it cannot stream); the device tells of it when it binds an app. From then on the store
        gives the answer the launch gives, also after a restart of the Hub, until the device reports something else."""
        need = {"screen": {"kind": "display.scene", "count": "all", "optional": False, "where": {}}, "mic": {"kind": "audio.mic", "count": "one", "optional": False, "where": {}}}
        spec = {"id": "recorder", "needs": need, "settings": {}, "summary": "", "tags": []}

        async def go():
            async with Rig("waveshare-esp32-c6-touch-lcd-1.83", [self.mine.root], layer=True) as rig:
                self.assertFalse(rig.store_fit(spec)["fits"])                       # nothing says that it has one
                self.assertTrue(rig.launch(spec)[0])
                self.assertTrue(rig.store_fit(spec)["fits"])
                await rig.env.hub.storage.settled()
                saved = rig.env.deployer.state.load()                                # what a Hub that starts again reads
                self.assertIn({"id": "own-audio.mic", "kind": "audio.mic"}, saved["nodes"]["dev"]["own"])
                picky = dict(spec, needs=dict(need, mic=dict(need["mic"], where={"rate": 16000})))
                self.assertFalse(rig.store_fit(picky)["fits"])                       # nothing is known of it but that it is there
                hub = rig.env.hub
                ep = hub.registry[rig.env.nodes["dev"].client.node_id].ep
                hub.devbind.m_bind(ep, {"app": {"id": "x", "version": "1", "contract_version": 1}, "needs": [], "own": [], "perms": {}})
                self.assertFalse(rig.store_fit(spec)["fits"])                       # this boot has no driver for it
        run(go())

    def test_a_where_that_a_model_does_not_meet_is_refused_by_all_three_routes(self):
        """The old `fit` only asked whether the kind exists, so the store said "fits" for an app that the launch then stopped."""
        async def go():
            seen = {"refused": 0, "accepted": 0}
            for model in self.models:
                widths = [c["spec"].get("width", 0) for c in board_caps(model) if c["kind"] == "display.scene"]
                if not widths:
                    continue
                async with Rig(model, [self.mine.root]) as rig:
                    fits, spec, why = await rig.workbench("need-wide")
                    store, launch = rig.store_fit(spec), rig.launch(spec)
                    want = max(widths) >= 700
                    self.assertEqual((fits, store["fits"], launch[0]), (want,) * 3, model)
                    if not want:
                        self.assertTrue(kind_exists(model, "display.scene"))            # the old fit would have said yes: the kind is there
                        self.assertIn("width >= 700", " ".join(why + store["reasons"] + launch[1]))
                    seen["accepted" if want else "refused"] += 1
            return seen
        seen = run(go())
        self.assertTrue(seen["refused"] and seen["accepted"], seen)

    def test_the_system_layer_stands_in_for_a_kind_only_when_nothing_is_asked_of_it(self):
        """`sys.apps` is the system layer's: asked for without a condition it is there on every device that has such a layer; with a condition the Hub has nothing to judge it by."""
        needs = {"c": {"kind": "sys.apps", "count": "one", "optional": False, "where": {}}}
        plain = {"id": "x", "needs": needs, "settings": {}, "summary": "", "tags": []}
        picky = {"id": "y", "needs": {"c": dict(needs["c"], where={"zone": "x"})}, "settings": {}, "summary": "", "tags": []}
        caps = [P.Known(1, "n", "b", {"id": "i", "kind": "sys.install", "spec": {}, "data": {}, "methods": ["list"]}, True)]
        self.assertTrue(P.verdict(plain, "n", caps)["fits"])
        self.assertFalse(P.verdict(picky, "n", caps)["fits"])


class RoomTests(unittest.TestCase):
    def test_room_is_judged_from_the_reported_storage_and_unknown_room_refuses_nobody(self):
        none = {"present": False}
        card = {"present": True, "total_kb": 1000, "used_kb": 100}
        full = {"present": True, "total_kb": 1000, "used_kb": 990}
        self.assertIsNone(P.storage_room(None, 100))
        self.assertIsNone(P.storage_room({"ready": False, "sd": card, "internal": card}, 100))
        self.assertIsNone(P.storage_room({"ready": True, "sd": card, "internal": card}, None))
        room = P.storage_room({"ready": True, "sd": none, "internal": card}, 100_000)             # 2 x 100 000 + 8 192 bytes = 203 KB needed
        self.assertEqual(room, {"sd": {"ok": False, "free_kb": None}, "internal": {"ok": True, "free_kb": 900}})
        self.assertEqual(P.storage_room({"ready": True, "sd": card, "internal": full}, 460_000)["sd"]["ok"], False)      # 907 KB needed, 900 free
        self.assertEqual(P.storage_room({"ready": True, "sd": {"present": True}, "internal": full}, 460_000)["sd"], {"ok": True, "free_kb": None})   # a total that is not known is not refused

    def test_no_room_anywhere_is_a_reason_and_room_on_one_side_is_enough(self):
        spec = {"id": "x", "needs": {}, "settings": {}, "summary": "", "tags": []}
        screen = P.Known(1, "n", "b", {"id": "screen", "kind": "display.scene", "spec": {}, "data": {}, "methods": []}, True)
        spec["needs"]["s"] = {"kind": "display.scene", "count": "all", "optional": False, "where": {}}
        card = {"present": True, "total_kb": 1000, "used_kb": 100}
        full = {"present": True, "total_kb": 1000, "used_kb": 995}
        ok = P.verdict(spec, "n", [screen], storage={"ready": True, "sd": full, "internal": card}, package_bytes=100_000)
        self.assertTrue(ok["fits"], ok)
        no = P.verdict(spec, "n", [screen], storage={"ready": True, "sd": full, "internal": full}, package_bytes=100_000)
        self.assertFalse(no["fits"])
        self.assertEqual(no["lacks"], [])                                                          # not a lack of the device: the store still lists the app, with `room`
        self.assertIn("not enough room", no["reasons"][0])
        self.assertFalse(no["room"]["sd"]["ok"] or no["room"]["internal"]["ok"])

    def test_the_store_asks_the_rule_with_what_the_device_reported(self):
        async def go():
            async with Rig("waveshare-esp32-c6-touch-lcd-1.83", [Repo(tempfile.mkdtemp(prefix="edgeweave-room-", dir="/var/tmp")).root]) as rig:
                self.addCleanup(shutil.rmtree, rig.workspaces[0], True)
                app = {"id": "x", "needs": {"s": {"kind": "display.scene", "count": "all", "optional": False, "where": {}}}, "settings": {}, "summary": "", "tags": []}
                self.assertTrue(rig.store_fit(app)["fits"])
                rig.store.record["dev"] = {"apps": {}, "builtin": [], "storage": {"ready": True, "sd": {"present": False}, "internal": {"present": True, "total_kb": 100, "used_kb": 90}}}
                self.assertTrue(rig.store.fit(app, "dev")["fits"])                                       # the size is not known: nobody is refused
                v = rig.store.fit(app, "dev", 50_000)
                self.assertFalse(v["fits"])
                self.assertEqual(v["lacks"], [])
        run(go())


if __name__ == "__main__":
    unittest.main()
