"""Apps that need the system layer of a device (its title row, its keys, its app host): which device has one, what a try-out device may do with an app nobody has
installed yet, what an install through the Hub says about such an app, how its files get onto a device, and what the page says while there is no picture yet.

The devices are fakes in this process and the services answer with made-up data: nothing real is read or acted on."""
import asyncio
import contextlib
import json
import shutil
import subprocess
import unittest

from hub import appinstall, msg
from hub import deployplan as P
from hub.client import RpcError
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


async def call(client, to, cap, method, args, app):
    """A request with the identity of an app, as a device's system layer sends it (Client.rpc has none)."""
    if app is None:
        return await client.rpc(to, cap, method, args)
    from contract import cbor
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
