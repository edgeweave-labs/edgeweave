"""Apps that need the system layer of a device (its title row, its keys, its app host): which device has one, what a try-out device may do with an app nobody has
installed yet, what an install through the Hub says about such an app, how its files get onto a device, and what the page says while there is no picture yet.

The devices are fakes in this process and the services answer with made-up data: nothing real is read or acted on."""
import asyncio
import contextlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import contract
from contract import cbor
from hub import appinstall, msg
from hub import deployplan as P
from hub.apphost import AppHost
from hub.client import Client, RpcError
from hub.scope import TryOutScope
from plugins import library
from tests.support import ROOT
from tests.support_deploy import C6, HOST, ProdEnv
from workbench.core import Workbench
from workbench.deployview import DeployView

SCREEN = '[needs.s]\nkind = "display.scene"\ncount = "one"\n'
CHROME = '[needs.c]\nkind = "ui.chrome"\ncount = "one"\n'
LUA = 'require "weave".log("hi")\n'


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def need(kind, optional=False, count="one"):
    return {"kind": kind, "count": count, "optional": optional, "where": {}}


def known(node, *kinds):
    return [P.Known(1, node, "b", {"id": "c%d" % i, "kind": k, "spec": {}, "data": {}, "methods": ["show"]}, True) for i, k in enumerate(kinds)]


class WhoHasASystemLayer(unittest.TestCase):
    spec = {"needs": {"s": need("display.scene"), "c": need("ui.chrome")}}

    def test_only_a_device_that_takes_apps_itself_provides_what_the_contract_marks_local(self):
        bare = P.verdict(self.spec, "d", known("d", "display.scene"))
        self.assertFalse(bare["fits"], "nothing on this device draws a title row")
        self.assertIn("system layer", bare["reasons"][0])
        self.assertTrue(P.verdict(self.spec, "d", known("d", "display.scene", "sys.install"))["fits"])
        self.assertTrue(P.verdict(self.spec, "d", known("d", "display.scene"), known("d", "sys.app", "ui.chrome"))["fits"], "what the device reported of itself counts")

    def test_the_needs_that_only_a_system_layer_meets(self):
        spec = {"needs": {"s": need("display.scene"), "c": need("ui.chrome"), "k": need("sys.app"), "t": need("raster.text"), "m": need("audio.mic"), "n": need("sys.notify", optional=True)}}
        caps = known("d", "display.scene", "sys.install", "audio.mic")
        self.assertIn("raster.text", library.service_kinds())
        self.assertEqual(P.system_needs(spec, ["d"], caps, library.service_kinds()), ["c", "k"], "not the text a service lends (running or not), the microphone it declares, what is optional")


class TryOutDevice(unittest.TestCase):
    """`t.dev` tries the app `t` out; `mine` is a device like any other. Both ask as the app on the device does (with its identity) and as the device itself."""

    def test_it_reads_and_acts_on_nothing_but_itself(self):
        async def go():
            async with ProdEnv() as env:
                env.deployer.tryout.owner_of = lambda name: "t" if name == "t.dev" else None
                host = await env.add_node("host", HOST)
                mine, tried = await env.add_node("mine", C6), await env.add_node("t.dev", C6)
                acted = []
                answers, host.client.rpc_handler = host.client.rpc_handler, None

                async def answer(source, req):
                    acted.append((req["cap"], req["method"]))
                    return {"ok": True, "message": "done"} if req["cap"] == "actions" else await answers(source, req)
                host.client.rpc_handler = answer
                app = {"id": "t", "version": "1", "contract_version": 1}
                needs = [{"name": n, "kind": k, "count": "one", "optional": True, "where": {}} for n, k in (("s", "display.scene"), ("act", "host.actions"), ("read", "host.status"), ("apps", "hub.apps"))]
                hub, bound = env.hub.hub_id, {}
                for n in (mine, tried):
                    r = await n.client.rpc(hub, "bind", "bind", {"app": app, "needs": needs, "own": [{"id": "screen", "kind": "display.scene"}], "perms": {"control": "auto", "net": "auto", "mic": "auto"}})
                    self.assertTrue(r["ok"], r)
                    bound[n] = [b["name"] for b in r["bindings"] if b["caps"]]
                self.assertIn("act", bound[mine])
                self.assertEqual(bound[tried], ["s", "read"], "what acts is not offered to the app")

                screen = {"scene": {"background": "white", "elements": []}}
                acts = [(host.client.node_id, "actions", "run", {"id": "x"}), (mine.client.node_id, "screen", "show", screen), (hub, "deploy", "status", {}), (hub, "devices", "list", {}),
                        (hub, "hub", "apps_list", {}), (hub, "no-such", "x", {})]
                for to, cap, method, args in acts:
                    for who in (None, app):
                        with self.assertRaises(RpcError) as e:
                            await call(tried.client, to, cap, method, args, who)
                        self.assertIn("permission_denied", str(e.exception), (cap, method, who))
                self.assertEqual(acted, [], "nothing reached the service")
                self.assertTrue((await call(tried.client, host.client.node_id, "hoststatus", "read", {}, app))["now"])
                self.assertEqual(acted, [("hoststatus", "read")])
                self.assertTrue((await call(mine.client, host.client.node_id, "actions", "run", {"id": "x"}, app))["ok"], "another device is not held back")
        run(go())


    def test_no_call_of_it_reaches_another_device_whatever_the_contract_calls_the_capability(self):
        """`input.touch` is of the class `read`, and one of its calls turns the axes of the panel for good. So this goes through every method there is, not through a list of the ones that
        change something: what the contract gets tomorrow is in it."""
        async def go():
            async with ProdEnv() as env:
                env.deployer.tryout.owner_of = lambda name: "t" if name == "t.dev" else None
                tried = await env.add_node("t.dev", C6)
                real, told = await everything(env)
                app = {"id": "t", "version": "1", "contract_version": 1}
                r = await tried.client.rpc(env.hub.hub_id, "bind", "bind", {"app": app, "needs": [], "own": [], "perms": {"control": "auto", "net": "auto", "mic": "auto", "overlay": "auto"}})
                self.assertTrue(r["ok"], r)
                asked = [(d["id"], m) for d in env.hub.registry[real.node_id].caps for m in d["methods"]]
                self.assertIn(("input.touch", "calibration_set"), asked)
                got = {}
                for cap, method in asked:
                    for who in (None, app):
                        try:
                            got[cap, method, bool(who)] = await call(tried.client, real.node_id, cap, method, {}, who)
                        except RpcError as e:
                            got[cap, method, bool(who)] = str(e)
                through = sorted({"%s.%s" % k[:2] for k, v in got.items() if not str(v).startswith("permission_denied")})
                self.assertEqual(through, [], "not refused")
                self.assertEqual(told, [], "nothing reached the device")
                seen = []
                await tried.client.subscribe(real.node_id, real.topics["sense.temperature", "value"], lambda *a: seen.append(a))
                await real.publish(real.topics["sense.temperature", "value"], cbor.dumps(21.5))
                await env.wait_for(lambda: seen)
                await real.close()
        run(go())

    def test_a_device_is_no_service_because_it_names_a_file_that_says_so(self):
        """What a device reports as its model is looked up in the library and never opened as a path."""
        self.assertTrue(library.is_service("host-services"))
        self.assertFalse(library.is_service(C6))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "mine.toml"
            p.write_text('id = "host-services"\nchip = "host"\n[[capability]]\nid = "s"\nkind = "host.status"\n', encoding="utf-8")
            self.assertEqual(library.load_board(str(p))["chip"], "host", "the file says so")
            self.assertFalse(library.is_service(str(p)))

    def test_the_app_is_offered_what_another_device_publishes_and_nothing_that_can_be_told_something(self):
        async def go():
            async with ProdEnv() as env:
                env.deployer.tryout.owner_of = lambda name: "t" if name == "t.dev" else None
                await env.add_node("host", HOST)
                tried, plain = await env.add_node("t.dev", C6), await env.add_node("mine", C6)
                real, _ = await everything(env)
                kinds = ("sense.temperature", "input.touch", "sys.log", "sys.clock", "host.status")
                needs = [{"name": k, "kind": k, "count": "one", "optional": True, "where": {}} for k in kinds]
                got = {}
                for n in (tried, plain):
                    r = await n.client.rpc(env.hub.hub_id, "bind", "bind", {"app": {"id": "t", "version": "1", "contract_version": 1}, "needs": needs, "own": [], "perms": {}})
                    got[n.name] = {b["name"]: [c["node"] for c in b["caps"]] for b in r["bindings"]}
                self.assertEqual(got["mine"]["input.touch"], ["real"], "an installed app is not held back")
                self.assertEqual(got["t.dev"], {"sense.temperature": ["real"], "input.touch": [], "sys.log": [], "sys.clock": ["host"], "host.status": ["host"]})
                await real.close()
        run(go())

    def test_an_app_that_is_tried_out_in_a_process_of_the_hub_is_held_to_the_same(self):
        """Asked at the Hub, with nothing in between that chooses what the app is given."""
        async def go():
            async with ProdEnv() as env:
                real, told = await everything(env)
                with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                    (Path(d) / "app.toml").write_text('id = "t"\nsummary = "x"\n[needs.touch]\nkind = "input.touch"\ncount = "one"\n')
                    (Path(d) / "main.lua").write_text('local w = require "weave"\nw.log("said " .. tostring(w.need("touch"):calibration_reset().error))\n')
                    for scope, ends in ((None, "said nil"), (TryOutScope("draft:t", "t", lambda: {"t.dev"}), "permission_denied")):
                        told.clear()
                        host = AppHost(env.hub, d, endpoint_prefix="draft", scope=scope)
                        await host.start()
                        said = lambda: [e["msg"] for e in env.hub.trace.events if e["ev"] == "app_log" and e["msg"].startswith("said")]  # noqa: B023, E731
                        await env.wait_for(lambda: said() and ends in said()[-1])        # noqa: B023
                        await host.stop()
                        self.assertEqual(told, [("input.touch", "calibration_reset")] if scope is None else [])
                await real.close()
        run(go())


async def everything(env, name="real"):
    """A device that is nobody's try-out and has every capability of the contract with all its methods (its id is its kind). Returns (its client, what it was told)."""
    kinds, caps, topics, told = contract.load()["capabilities"], [], {}, []
    blank = {"int": 1, "float": 1.0, "text": "x", "bool": False}
    specs = {c["kind"]: c["spec"] for c in library.load_board(C6)["capability"] if c.get("spec")}           # the Hub looks at what a screen says of itself: those of a real model
    for kind, c in kinds.items():
        for data in c["data"]:
            topics[kind, data] = 0x2000 + len(topics)
        caps.append({"id": kind, "kind": kind, "spec": specs.get(kind) or {f: [] if t.startswith("list<") else blank.get(t, "slow") for f, t in c["spec"].items() if not t.endswith("?")},
                     "data": {data: topics[kind, data] for data in c["data"]}, "methods": sorted(c["methods"])})
    real = Client(name, "some-board", caps, env.hub.token)
    real.topics = topics

    async def answer(_source, req):
        told.append((req["cap"], req["method"]))
        return {"ok": True}
    real.rpc_handler = answer
    await real.connect("127.0.0.1", env.hub.port)
    await env.wait_for(lambda: real.node_id in env.hub.registry)
    missing = {c["id"] for c in caps} - {d["id"] for d in env.hub.registry[real.node_id].caps}
    assert not missing, "not taken by the Hub: %s" % missing
    return real, told


async def call(client, to, cap, method, args, app):
    """A request with the identity of an app, as a device's system layer sends it (Client.rpc has none)."""
    if app is None:
        return await client.rpc(to, cap, method, args)
    client._ids += 1
    rid, fut = 50000 + client._ids, asyncio.get_running_loop().create_future()
    client._rpcs[rid] = fut
    await client.publish(client.T["rpc_request"], cbor.dumps({"id": rid, "to": to, "cap": cap, "method": method, "args": args, "app": app}))
    rep = await asyncio.wait_for(fut, 5)
    if not rep["ok"]:
        raise RpcError(rep["error"])
    return rep["result"]


class InstallThroughTheHub(unittest.TestCase):
    def test_an_app_for_the_system_layer_is_not_installed_as_a_process_of_the_hub(self):
        """It was "installed" and then waited for ever: the Hub has no title row to give it."""
        async def go():
            async with ProdEnv() as env:
                n = await env.add_node("host", HOST)
                pda = await env.add_node("pda", C6)
                self.assertTrue(n and pda)
                env.repo.commit("sysapp", "one", toml='id = "sysapp"\nsummary = "x"\n' + SCREEN + CHROME, lua=LUA)
                r = await env.deploy("sysapp", ["pda"], wait=0)
                self.assertEqual((r["ok"], r["code"]), (False, "blocked"), "no system layer at all")
                pda.caps.append({"id": "install", "kind": "sys.install", "spec": {}, "data": {}, "methods": ["list"]})
                await pda.client.close()
                await pda.connect("127.0.0.1", env.hub.port)
                await env.settle()
                r = await env.deploy("sysapp", ["pda"], wait=0)
                self.assertEqual((r["ok"], r["code"]), (False, "on_device"), r)
                self.assertIn("weave app install sysapp --device pda", r["reasons"][0])
                self.assertEqual(env.deployer.data["deployments"], {})
        run(go())


class Push(unittest.TestCase):
    FILES = {"app.cbor": b"m" * 700, "main.lua": b"l" * 900}

    def push(self, fails=None):
        calls = []

        async def device(method, args=None, timeout=None):
            calls.append((method, args))
            if method == fails:
                return {"ok": False, "error": "no room"}
            return {"state": "done"} if method == "status" else {"ok": True, "chunk_max": 1024}
        return run(appinstall.push(device, "dev", "a", "r1", self.FILES, "internal", {"control": "auto"})), calls

    def test_the_files_arrive_in_order_with_what_they_are_checked_against(self):
        bad, calls = self.push()
        self.assertIsNone(bad)
        begin = calls[0][1]
        self.assertEqual((begin["id"], begin["rev"], begin["target"], begin["perms"], [(f["p"], f["n"]) for f in begin["files"]]),
                         ("a", "r1", "internal", {"control": "auto"}, [("app.cbor", 700), ("main.lua", 900)]))
        self.assertEqual(b"".join(a["data"] for m, a in calls if m == "chunk"), b"".join(self.FILES.values()))
        self.assertEqual([m for m, _ in calls][-2:], ["commit", "status"])

    def test_a_refusal_says_why(self):
        for step, code in (("begin", "device_refused"), ("chunk", "transfer_failed"), ("commit", "device_refused")):
            bad, _ = self.push(step)
            self.assertEqual((bad["ok"], bad["code"], bad["reasons"]), (False, code, ["no room"]))


class WhyThereIsNoPicture(unittest.TestCase):
    NOTE = msg.dump(msg.T("plan.no_provider", what="x"))

    def test_the_page_gets_the_reason_in_its_own_language(self):
        class Client:
            hub_id = 1

            async def rpc(self, _to, _cap, method, _args, timeout=0):
                return {"nodes": {"nodes": []}, "status": {"deployments": [], "now": 0}, "schedule_get": {"schedules": []},
                        "drafts": {"drafts": [{"app": "a", "targets": ["a.dev"], "state": "waiting", "since": 1.0, "note": WhyThereIsNoPicture.NOTE, "command": "weave x", "folder": "/secret"}]}}[method]

        class Bench:
            client, nodes, board_names, sent = Client(), {}, {}, []

            def _notify_nodes(self):
                self.sent.append("nodes")

            def _broadcast(self, event, make):
                self.sent.append((event, make("zh-TW")["drafts"]))
        wb = Bench()
        run(DeployView(wb).refresh())
        self.assertEqual(wb.sent[1], "nodes", "the reason is there before the devices are drawn")
        self.assertEqual(wb.sent[0], ("deploy", [{"app": "a", "targets": ["a.dev"], "state": "waiting", "since": 1.0, "note": "能力池裡現在沒有x的提供者", "command": "weave x"}]))

    def test_a_step_of_a_draft_is_fetched_when_it_happens_and_not_with_the_next_look(self):
        class Bench:
            polls = 0

            def __init__(self):
                self.deploy = self.devices = self

            def poke(self):
                self.polls += 1
        for ev, polls in (("draft_step", 1), ("draft_up", 1), ("app_log", 0)):
            wb = Bench()
            with contextlib.suppress(AttributeError):              # what the page does with the event besides is not looked at here
                Workbench._ingest(wb, {"ev": ev, "t": 1.0, "n": 1})
            self.assertEqual(wb.polls, polls, ev)

    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_the_reason_and_the_command_stand_next_to_the_picture_while_the_draft_waits(self):
        drafts = [{"app": "a", "targets": ["a.dev"], "state": "waiting", "note": "build it first", "command": "weave sim x --build", "since": 1}, {"app": "b", "targets": ["b.dev"], "state": "running", "note": None}]
        js = """
        global.window = {}; global.document = { querySelectorAll: () => [] }; global.setInterval = () => 0; global.T = (k, v) => k; global.I18N = { has: () => false };
        const h = (tag, a, ...kids) => ({ tag, a, kids }), text = x => x == null || x === false ? '' : Array.isArray(x) ? x.map(text).join(' ') : x.kids ? text(x.kids) : String(x);
        window.EW = { h, icon: k => '<' + k + '>', agoEl: (t, k) => k, store: { hub: { deploy: true, wall0: 0 }, deploy: { enabled: true, deployments: [], drafts: %s } } };
        require(%s);
        console.log(JSON.stringify(['a.dev', 'b.dev'].map(n => text(window.Deploy.draftNotes(n)))));
        """ % (json.dumps(drafts), json.dumps(str(ROOT / "workbench/static/deploy.js")))
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        a, b = json.loads(out.stdout)
        self.assertIn("build it first", a)
        self.assertIn("weave sim x --build", a)
        self.assertEqual(b, "")


if __name__ == "__main__":
    unittest.main()
