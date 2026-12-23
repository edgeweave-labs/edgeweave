"""Methods that are the owner's own decision (`owner_decision = true` in a contract): the Hub refuses them to everybody but the owner's tool and the apps the owner named (`owner_apps`), whatever the
mode of the class. A real Hub, a node that offers such a method, and every kind of caller there is."""
import asyncio
import contextlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import contract
import plugins
from cli import diagnose
from contract import cbor
from hub.apphost import AppEndpoint
from hub.client import Client, RpcError
from hub.control import HubControl
from hub.deploy import _Caller
from hub.perms import APP, DEVICE, DEVICE_APP, HUB, NAMED_APP, OTHER_KEY, OWNER, OWNER_ONLY, OWNERS_TOOL, Policy, Subject
from hub.scope import Scope
from tests.support_async import TOKEN, HubEnv, asynctest, temp_decl
from tests.test_one_planner import run
from tests.test_slow_disk import PROMPT, Beat, SlowDisk
from workbench import narrate

ROOT = Path(__file__).resolve().parent.parent
KIND = "desk.questions"
CONTRACT = """
[capability."desk.questions"]
permission = "control"
  [capability."desk.questions".methods.list]
  args = {}
  result = { n = "int" }
  [capability."desk.questions".methods.answer]
  owner_decision = true
  args = { id = "text" }
  result = { ok = "bool" }
"""
KEYS = {"desk-1": bytes(range(32)), "desk-2": bytes(range(1, 33))}


def fragment(text, pid="desk"):
    with tempfile.TemporaryDirectory(prefix="edgeweave-owner-") as d:
        f = Path(d) / "contract.toml"
        f.write_text(text, encoding="utf-8")
        return plugins.loader._load_fragment(f, pid, contract.base())


class Rig:
    """A Hub whose contract has the marked method, the node that offers it, and two devices that connect with their keys."""

    def __init__(self, test, owner_apps=(("desk-1", "notes"),), text=CONTRACT, modes=None):
        self.c = contract.load(extra=[fragment(text)])
        self.patch = mock.patch.object(contract, "load", lambda extra=None: self.c)
        self.patch.start()
        test.addCleanup(self.patch.stop)
        self.env = HubEnv(test, keys=KEYS, lan_listen=("127.0.0.1", 0), policy=Policy(self.c["permissions"], modes, owner_apps))
        self.answered = []

    async def __aenter__(self):
        env = await self.env.__aenter__()
        self.hub = env.hub
        self.control = HubControl(env.hub, Path(tempfile.gettempdir()) / "none")
        self.node = await env.client("desk", [{"id": "q", "kind": KIND, "spec": {}, "data": {}, "methods": ["list", "answer"]}])

        def handler(source, req):
            if req["method"] == "answer":
                self.answered.append(req["args"]["id"])
                return {"ok": True}
            return {"n": 1}
        self.node.rpc_handler = handler
        return self

    async def __aexit__(self, *exc):
        self.control.close()
        await self.env.__aexit__(*exc)

    async def device(self, name, app="notes", key=True, answer="auto"):
        """A device that has bound an app; key=False: it came in on the local listener with the token and only calls itself `name`."""
        c = Client(name, "pda", [], "" if key else TOKEN, key=KEYS[name] if key else None)
        await c.connect("127.0.0.1", self.hub.lan_port if key else self.hub.port)
        self.env.clients.append(c)
        if app:
            r = await c.rpc(c.hub_id, "bind", "bind", {"app": self.app(app), "needs": [], "own": [], "perms": {"control": answer}})
            assert r["ok"], r
        return c

    @staticmethod
    def app(name):
        return {"id": name, "version": "1", "contract_version": 1}

    async def call(self, c, app=None, method="answer", tag="x"):
        rid = c._next()
        c._rpcs[rid] = fut = asyncio.get_running_loop().create_future()
        req = {"id": rid, "to": self.node.node_id, "cap": "q", "method": method, "args": {"id": tag} if method == "answer" else {}, **({"app": self.app(app)} if app else {})}
        await c.publish(c.T["rpc_request"], cbor.dumps(req))
        rep = await asyncio.wait_for(fut, 5)
        return "ok" if rep["ok"] else rep["error"]


def rigged(**kw):
    def deco(fn):
        def wrapper(self):
            async def go():
                async with Rig(self, **kw) as r:
                    await fn(self, r)
            run(go())
        wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
        return wrapper
    return deco


class Table(unittest.TestCase):
    async def proved(self, policy, *keys):
        """They all come in at the same moment."""
        return await asyncio.gather(*(policy.devices.proved("desk-1", k) for k in keys))

    def test_only_the_owner_and_the_named_app_whatever_the_mode(self):
        named = ("desk-1", "notes")
        yes = [Subject(OWNER, "tool"), Subject(DEVICE_APP, "app:notes@desk-1", answered=True, at=named, key="k")]
        no = [Subject(HUB, "hub"), Subject(APP, "app:notes", approved=frozenset({"control"})), Subject(DEVICE, "desk-1"), Subject(DEVICE_APP, "app:notes@desk-1", answered=True),
              Subject(DEVICE_APP, "app:notes@desk-2", answered=True, at=("desk-2", "notes"), key="k"), Subject(DEVICE_APP, "app:other@desk-1", answered=True, at=("desk-1", "other"), key="k"), Subject("new", "x", at=named, key="k"),
              Subject(DEVICE_APP, "app:notes@desk-1", answered=True, at=named)]
        other = Subject(DEVICE_APP, "app:notes@desk-1", answered=True, at=named, key="k2")
        for mode in ("auto", "ask"):
            p = Policy(["control"], {"control": mode}, [named])
            self.assertEqual(p.decide("control", yes[1], True), (False, OTHER_KEY))                                    # that device was not here yet
            self.assertEqual(asyncio.run(self.proved(p, "k", "k2", "k")), [True, False, True])                          # the first one is it, and stays it
            self.assertEqual(p.decide("control", other, True), (False, OTHER_KEY))
            for s in yes:
                self.assertEqual(p.decide("control", s, True), (True, mode), s)
            for s in no:
                self.assertEqual(p.decide("control", s, True), (False, OWNER_ONLY), s)
        self.assertEqual([Policy(["control"], {"control": "deny"}, [named]).decide("control", s, True) for s in yes], [(False, "deny")] * 2)
        self.assertEqual([Policy(["control"]).decide("control", s, True)[0] for s in yes], [True, False])          # nobody named: the owner's tool only


class Calls(unittest.TestCase):
    def refused(self, r, got):
        self.assertTrue(got.startswith("denied: 只有主人准許的 App"), got)
        self.assertLessEqual(len(got), 100)
        self.assertEqual(r.answered, [])                                       # the node never saw it
        self.assertEqual([(e["mode"], e["decision"]) for e in r.hub.trace.find("perm") if e["action"] == "answer"][-1], (OWNER_ONLY, "deny"))

    @rigged()
    async def test_the_named_app_on_the_named_device_may(self, r):
        self.assertEqual(await r.call(await r.device("desk-1"), "notes", tag="a1"), "ok")
        self.assertEqual(r.answered, ["a1"])

    @rigged()
    async def test_the_owners_tool_may(self, r):
        self.assertEqual(await r.call(await r.env.client("tool"), tag="t"), "ok")
        self.assertEqual(r.answered, ["t"])

    @rigged()
    async def test_another_app_on_that_device_may_not(self, r):
        got = await r.call(await r.device("desk-1", "other"), "other")
        self.refused(r, got)
        self.assertIn("other（desk-1）", got)
        ev = r.hub.trace.find("perm")[-1]
        said = narrate.render(narrate.narrate(ev, narrate.Ctx(1000.0)), "zh-TW")
        self.assertIn("代替你做決定", said)
        self.assertEqual(diagnose.permissions({}, "desk-1", [(0, ev)])["other"]["denied"], {OWNER_ONLY: 1})

    @rigged()
    async def test_the_same_app_on_another_device_may_not(self, r):
        self.refused(r, await r.call(await r.device("desk-2"), "notes"))

    @rigged()
    async def test_a_device_that_only_calls_itself_by_that_name_may_not(self, r):
        self.refused(r, await r.call(await r.device("desk-1", key=False), "notes"))

    @rigged()
    async def test_a_node_that_names_no_app_may_not(self, r):
        self.refused(r, await r.call(await r.device("desk-1")))                 # the named device, but not through its app
        self.refused(r, await r.call(await r.device("desk-2", None)))

    @rigged()
    async def test_the_provider_learns_from_its_own_call_that_this_hub_holds_it_back(self, r):
        self.assertTrue((await r.call(r.node)).startswith("denied:"))
        self.assertEqual((r.answered, r.hub.trace.find("perm")), ([], []))       # a question, not something that went wrong
        r.hub.policy.set("control", "ask")
        self.assertTrue((await r.call(r.node, method="list")).startswith("permission_denied:"))       # the class's refusal reads differently

    @rigged()
    async def test_an_app_that_runs_on_the_hub_may_not_even_when_approved(self, r):
        got = []
        host = SimpleNamespace(on_deliver=lambda ep, did, source, topic, payload: got.append(cbor.loads(payload)) if topic == r.hub.T["rpc_reply"] else None)
        ep = AppEndpoint(host, "notes")
        ep.approved = frozenset({"control", "read"})
        r.hub.register_app(ep)
        for method in ("list", "answer"):
            r.hub._rpc_request(ep, cbor.dumps({"id": 7, "to": r.node.node_id, "cap": "q", "method": method, "args": {"id": "x"} if method == "answer" else {}}))
            await asyncio.sleep(0.1)
        self.assertEqual([g["ok"] for g in got], [True, False], got)
        self.refused(r, got[-1]["error"])

    @rigged(owner_apps=())
    async def test_nobody_named_means_nobody_but_the_owner(self, r):
        self.refused(r, await r.call(await r.device("desk-1"), "notes"))
        self.assertEqual(await r.call(await r.env.client("tool")), "ok")

    @rigged()
    async def test_the_answer_on_the_device_and_the_class_still_count(self, r):
        self.assertTrue((await r.call(await r.device("desk-1", answer="deny"), "notes")).startswith("denied: the owner did not allow"))
        r.hub.policy.set("control", "deny")
        self.assertTrue((await r.call(await r.env.client("tool"))).startswith("permission_denied:"))
        self.assertEqual(r.answered, [])

    @rigged(owner_apps=())
    async def test_the_other_methods_of_the_capability_stay_as_they_were(self, r):
        for c, app in ((await r.device("desk-1"), "notes"), (await r.device("desk-2", None), None), (r.node, None)):
            self.assertEqual(await r.call(c, app, "list"), "ok")

    @rigged(owner_apps=(), text=CONTRACT.replace("  owner_decision = true\n", ""))
    async def test_without_the_mark_everybody_may(self, r):
        """What the mark is for: the same calls pass when it is taken away, so the refusals above come from it alone."""
        for c, app in ((await r.device("desk-1", "other"), "other"), (await r.device("desk-2", None), None), (r.node, None)):
            self.assertEqual(await r.call(c, app), "ok")

    @rigged(owner_apps=())
    async def test_a_gate_cannot_turn_another_call_into_the_marked_one(self, r):
        r.hub.rpc_gates.append(lambda ep, rec, decl, method, args: {"forward": ("q", "answer", {"id": "smuggled"})} if method == "list" else None)
        self.refused(r, await r.call(await r.device("desk-1"), "notes", "list"))


class RoundAbout(unittest.TestCase):
    """The ways round the list that a reviewer tried: another peer in the place of the named device, and another package in the place of the named app."""

    async def attempt(self, coro):
        try:
            return await coro
        except (RpcError, ConnectionError, asyncio.TimeoutError, OSError) as e:
            return "%s: %s" % (type(e).__name__, e)

    @rigged()
    async def test_the_key_of_another_device_is_not_that_device(self, r):
        c = Client("desk-1", "pda", [], "", key=KEYS["desk-2"])
        self.assertIsNotNone(await self.attempt(asyncio.wait_for(c.connect("127.0.0.1", r.hub.lan_port), 4)))
        self.assertNotIn("desk-1", [x.name for x in r.hub.registry.values()])

    @rigged()
    async def test_a_device_that_declares_another_name_does_not_get_its_rights(self, r):
        c = await r.device("desk-2")
        await self.attempt(asyncio.wait_for(c.publish(c.T["manifest"], cbor.dumps({"node_id": c.node_id, "name": "desk-1", "board": "pda", "auth": "", "contract_version": 1, "caps": []})), 3))
        await asyncio.sleep(0.2)
        got = await self.attempt(r.call(c, "notes"))
        self.assertNotEqual(got, "ok")
        self.assertEqual(r.answered, [])

    @rigged()
    async def test_the_token_in_the_place_of_the_device_and_back(self, r):
        self.assertEqual(await r.call(await r.device("desk-1"), "notes", tag="1"), "ok")
        self.assertTrue((await r.call(await r.device("desk-1", key=False), "notes", tag="2")).startswith("denied:"))
        dev = await r.device("desk-1", app=None)
        self.assertTrue((await r.call(dev, "notes", tag="3")).startswith("not_bound:"))        # what was bound before does not count for a new connection
        dev = await r.device("desk-1")
        self.assertEqual(await r.call(dev, "notes", tag="4"), "ok")
        self.assertTrue((await r.call(dev, "other", tag="5")).startswith("not_bound:"))
        self.assertTrue((await r.call(dev, None, tag="6")).startswith("denied:"))
        self.assertEqual(r.answered, ["1", "4"])

    @rigged()
    async def test_a_scoped_token_is_not_the_owner(self, r):
        scope = Scope("notes", lambda: ["desk"])
        r.hub.scope_for = lambda t: scope if t == "narrow" else None
        c = await r.env.client("agent", [], token="narrow")
        self.assertNotEqual(await r.call(c), "ok")
        self.assertNotEqual(await self.attempt(r.call(c, "notes")), "ok")
        self.assertEqual(r.answered, [])

    # ---- another package under the name of the app

    FILES = [{"p": n, "n": 4, "h": "00" * 32} for n in ("app.cbor", "main.lua")]
    BEGIN = {"id": "notes", "perms": {"control": "auto"}, "files": FILES}
    REPLACING = (("install", "begin", BEGIN), ("install", "remove", {"id": "notes"}), ("install", "rollback", {"id": "notes"}),
                 ("fw", "begin", {"version": "9", "size": 4, "sha256": "00" * 32}), ("fw", "rescue", {}))

    async def target(self, r, name="desk-1"):
        """The named device with a system layer: it takes packages and firmware. It never says no: what is refused was refused by the Hub."""
        dev = Client(name, "pda", [{"id": i, "kind": k, "spec": {}, "data": {}, "methods": sorted(r.c["capabilities"][k]["methods"])} for i, k in (("install", "sys.install"), ("fw", "sys.firmware"))],
                     "", key=KEYS[name])
        dev.asked = []

        def handler(source, req):
            dev.asked.append((req["cap"], req["method"]))
            return {"ok": True, **({"total": 0, "sd": True, "apps": []} if req["method"] == "list" else {})}
        dev.rpc_handler = handler
        await dev.connect("127.0.0.1", r.hub.lan_port)
        r.env.clients.append(dev)
        return dev

    async def send(self, r, c, dev, cap, method, args, app=None):
        rid = c._next()
        c._rpcs[rid] = fut = asyncio.get_running_loop().create_future()
        await c.publish(c.T["rpc_request"], cbor.dumps({"id": rid, "to": dev.node_id, "cap": cap, "method": method, "args": args, **({"app": r.app(app)} if app else {})}))
        rep = await asyncio.wait_for(fut, 5)
        return "ok" if rep["ok"] else rep["error"]

    def held(self, r, got, dev):
        self.assertTrue(got.startswith("denied: "), got)
        self.assertIn("owner_apps", got)
        self.assertLessEqual(len(got), 100)
        self.assertEqual(dev.asked, [])
        self.assertEqual((r.hub.trace.find("perm")[-1]["mode"], r.hub.trace.find("perm")[-1]["decision"]), (NAMED_APP, "deny"))

    @rigged()
    async def test_nobody_else_replaces_the_named_app_or_its_firmware(self, r):
        dev = await self.target(r)
        for connect, app in ((lambda: r.device("desk-2", "game"), "game"), (lambda: r.device("desk-2", None), None), (lambda: r.env.client("lamp", [temp_decl()]), None)):
            c = await connect()
            for cap, method, args in self.REPLACING:
                with self.subTest("%s %s.%s" % (app, cap, method)):
                    self.held(r, await self.send(r, c, dev, cap, method, args, app), dev)
        ev = r.hub.trace.find("perm")[-1]
        self.assertIn("只有你自己的工具", narrate.render(narrate.narrate(ev, narrate.Ctx(1000.0)), "zh-TW"))
        self.assertEqual(diagnose.permissions({}, "desk-2", [(0, e) for e in r.hub.trace.find("perm")])["game"]["denied"], {NAMED_APP: len(self.REPLACING)})

    @rigged()
    async def test_not_even_the_named_app_itself(self, r):
        dev = await self.target(r)
        r.hub.policy.owner_apps |= {("desk-2", "notes")}
        c = await r.device("desk-2", "notes")
        for cap, method, args in self.REPLACING:
            self.held(r, await self.send(r, c, dev, cap, method, args, "notes"), dev)

    @rigged()
    async def test_an_id_that_only_the_device_would_read_as_the_named_one(self, r):
        dev, c = await self.target(r), await r.env.client("lamp", [temp_decl()])
        for bad in ("NOTES", "Notes", "notes\0x", "notes ", "./notes", ""):
            with self.subTest(bad):
                self.held(r, await self.send(r, c, dev, "install", "begin", {**self.BEGIN, "id": bad}), dev)

    @rigged()
    async def test_the_owners_tool_and_the_hub_itself_may(self, r):
        dev, tool = await self.target(r), await r.env.client("tool")
        caller = _Caller(r.hub)
        r.hub.register_app(caller)
        for cap, method, args in self.REPLACING:
            self.assertEqual(await self.send(r, tool, dev, cap, method, args), "ok")
            self.assertTrue((await caller.call(dev.node_id, cap, method, args))["ok"])
        self.assertEqual(len(dev.asked), 2 * len(self.REPLACING))

    @rigged()
    async def test_everything_else_stays_as_it_was(self, r):
        dev, other = await self.target(r), await self.target(r, "desk-2")
        c = await r.env.client("lamp", [temp_decl()])
        for cap, method, args in (("install", "begin", {**self.BEGIN, "id": "game"}), ("install", "remove", {"id": "game"}), ("install", "list", {}), ("fw", "restart", {})):
            self.assertEqual(await self.send(r, c, dev, cap, method, args), "ok", method)
        for cap, method, args in self.REPLACING:
            self.assertEqual(await self.send(r, c, other, cap, method, args), "ok", method)                        # a device without a named app

    @rigged(owner_apps=())
    async def test_with_nobody_named_nothing_is_held_back(self, r):
        dev, c = await self.target(r), await r.env.client("lamp", [temp_decl()])
        for cap, method, args in self.REPLACING:
            self.assertEqual(await self.send(r, c, dev, cap, method, args), "ok", method)

    @rigged()
    async def test_a_gate_cannot_turn_another_call_into_a_replacement(self, r):
        dev, c = await self.target(r), await r.env.client("lamp", [temp_decl()])
        r.hub.rpc_gates.append(lambda ep, rec, decl, method, args: {"forward": ("install", "remove", {"id": "notes"})} if method in ("list", "remove") else None)
        self.held(r, await self.send(r, c, dev, "install", "list", {}), dev)

    @rigged()
    async def test_the_class_still_counts(self, r):
        dev = await self.target(r)
        r.hub.policy.set("control", "deny")
        self.assertTrue((await self.send(r, await r.env.client("tool"), dev, "install", "remove", {"id": "notes"})).startswith("permission_denied:"))
        r.hub.policy.set("control", "ask")
        self.held(r, await self.send(r, await r.device("desk-2", "game"), dev, "install", "remove", {"id": "notes"}, "game"), dev)


class OnlyThatDevice(unittest.TestCase):
    """The owner named a device, not a word: a device that gets the name later is another one, and no device decides which devices there are. The live Hub, with its state folder."""
    OTHER = bytes(range(1, 33))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="edgeweave-owner-", dir="/var/tmp")
        self.addCleanup(tmp.cleanup)
        self.cfg, self.state = Path(tmp.name) / "edgeweave.toml", Path(tmp.name) / "state"
        self.cfg.write_text('owner_apps = ["pda-9/notes"]\n', encoding="utf-8")
        self.state.mkdir(mode=0o700)
        self.pairing({"desk-2": self.OTHER})
        self.secrets = Path(tmp.name) / "secrets.env"
        self.secrets.touch(0o600)
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_CONFIG": str(self.cfg), "EDGEWEAVE_STATE_DIR": str(self.state)})
        p.start()
        self.addCleanup(p.stop)

    def pairing(self, keys):
        (self.state / "pairing.json").write_text(json.dumps({n: k.hex() for n, k in keys.items()}), encoding="utf-8")

    @contextlib.asynccontextmanager
    async def live(self):
        from hub.stack import Stack
        self.clients = []
        self.stack = await Stack(self.state, sources=[], listen_lan="127.0.0.1:0", secrets_file=self.secrets).start()
        try:
            self.tool = await self.client("tool", board="cli")
            yield self.stack.hub
        finally:
            for c in self.clients:
                await c.close()
            await self.stack.stop()

    async def client(self, name, key=None, caps=(), board="pda", app=None):
        hub = self.stack.hub
        c = Client(name, board, list(caps), "" if key else self.stack.token, key=key)
        await c.connect("127.0.0.1", hub.lan_port if key else hub.port)
        self.clients.append(c)
        if app:
            await c.rpc(c.hub_id, "bind", "bind", {"app": Rig.app(app), "needs": [], "own": [], "perms": {"control": "auto"}})
        return c

    async def devices(self, c, method, node="pda-9"):
        try:
            return await c.rpc(c.hub_id, "devices", method, {"node": node} if node else {})
        except RpcError as e:
            return str(e)

    async def gone(self, c):
        await c.close()
        async with asyncio.timeout(10):
            while c.name in self.stack.deployer._online() or getattr(self.stack.hub.registry.get(c.node_id), "ep", None) is not None:
                await asyncio.sleep(0.01)

    async def decides(self, key, name="pda-9", app="notes"):
        """What the Hub says when the app on this device calls a method that is the owner's decision; None: it may."""
        c = await self.client(name, key, [temp_decl()], app=app)
        ep = self.stack.hub.registry[c.node_id].ep
        got = self.stack.hub.devbind.check(ep, Rig.app(app), "control", KIND, "answer", owner_decision=True)
        await self.gone(c)
        return got

    def test_no_device_makes_removes_or_brings_back_a_device(self):
        async def go():
            async with self.live() as hub:
                self.assertTrue((await self.devices(self.tool, "pair"))["ok"])
                await self.gone(await self.client("pda-9", bytes.fromhex(json.loads((self.state / "pairing.json").read_text())["pda-9"]), [temp_decl()]))
                before = (self.state / "pairing.json").read_text()
                others = [await self.client("desk-2", self.OTHER, [temp_decl()], app="game"), await self.client("lamp", caps=[temp_decl()])]
                for mode in ("auto", "ask"):
                    hub.policy.set("control", mode)
                    for c in others:
                        for method, node in (("remove", "pda-9"), ("unpair", "pda-9"), ("pair", "new-1"), ("restore", "pda-9"), ("remove", "desk-2")):
                            with self.subTest("%s %s %s" % (mode, c.name, method)):
                                got = await self.devices(c, method, node)
                                self.assertIsInstance(got, str, got)
                                self.assertIn("denied: ", got)
                                ev = hub.trace.find("perm")[-1]
                                self.assertEqual((ev["action"], ev["mode"], ev["decision"]), (method, OWNERS_TOOL, "deny"))
                self.assertEqual((self.state / "pairing.json").read_text(), before)
                self.assertIn("只有你自己的工具", narrate.render(narrate.narrate(ev, narrate.Ctx(1000.0)), "zh-TW"))
                hub.policy.set("control", "auto")
                self.assertIn("devices", await self.devices(others[0], "list", None))                # looking, and a name people see, stay as they were
                self.assertTrue((await self.devices(self.tool, "remove"))["ok"])
                self.assertIn("denied: ", await self.devices(others[0], "restore"))
                self.assertTrue((await self.devices(self.tool, "restore"))["ok"])
                hub.policy.set("control", "deny")
                self.assertIn("permission_denied:", await self.devices(self.tool, "remove"))
        run(go())

    def test_another_device_that_gets_the_name_does_not_get_the_right(self):
        """The way a reviewer took: the named device is removed, its time to be restored runs out, and the name is paired again."""
        async def go():
            async with self.live() as hub:
                old = bytes.fromhex((await self.devices(self.tool, "pair"))["key"])
                self.assertIsNone(await self.decides(old))
                self.assertIsNone(await self.decides(old))                                            # as often as it connects
                self.assertTrue((await self.devices(self.tool, "remove"))["ok"])
                self.assertTrue((await self.devices(self.tool, "restore"))["ok"])
                self.assertIsNone(await self.decides(old))                                            # the same device is back
                self.assertTrue((await self.devices(self.tool, "remove"))["ok"])
                self.assertTrue((await self.devices(self.tool, "unpair"))["ok"])
                clock = self.stack.deployer.clock
                self.stack.deployer.clock = lambda: clock() + 400 * 86400
                await self.devices(self.tool, "list", None)
                new = bytes.fromhex((await self.devices(self.tool, "pair"))["key"])
                got = await self.decides(new)
                self.assertTrue((got or "").startswith("denied: "), got)
                self.assertIn("pda-9", got)
                self.assertLessEqual(len(got), 100)
                ev = hub.trace.find("perm")[-1]
                self.assertEqual((ev["mode"], ev["decision"]), (OTHER_KEY, "deny"))
                self.assertIn("換了", narrate.render(narrate.narrate(ev, narrate.Ctx(1000.0)), "zh-TW"))
                self.assertEqual(diagnose.permissions({}, "pda-9", [(0, ev)])["notes"]["denied"], {OTHER_KEY: 1})
            async with self.live():                                                                   # nor after a restart, when the new key stands in the pairing file
                self.assertTrue((await self.decides(new) or "").startswith("denied: "))
            self.assertEqual(stat.S_IMODE((self.state / "owner_devices.json").stat().st_mode), 0o600)
            for key in (old, new):
                self.assertNotIn(key.hex(), (self.state / "owner_devices.json").read_text())
        run(go())

    def test_the_owner_names_the_new_device_by_naming_it_again(self):
        old, new = b"a" * 32, b"b" * 32

        async def once(key):
            self.pairing({"pda-9": key})
            async with self.live():
                return await self.decides(key)

        async def go():
            self.assertIsNone(await once(old))
            self.assertIsNotNone(await once(new))
            for how in (["set", "owner_apps", "pda-9/notes"], ["unset", "owner_apps"]):
                r = await asyncio.to_thread(subprocess.run, [sys.executable, "bin/weave", "config", *how], cwd=ROOT, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertFalse((self.state / "owner_devices.json").exists())
                if how[0] == "set":
                    self.assertIsNone(await once(new))
                    self.assertIsNotNone(await once(old))
            self.assertIsNotNone(await once(new))                                                     # nobody is named
        run(go())

    def test_a_name_that_was_taken_off_the_list_is_forgotten(self):
        async def once(key, named):
            self.cfg.write_text("owner_apps = %s\n" % json.dumps(named), encoding="utf-8")
            self.pairing({"pda-9": key})
            async with self.live():
                return await self.decides(key)

        async def go():
            self.assertIsNone(await once(b"a" * 32, ["pda-9/notes"]))
            self.assertIsNotNone(await once(b"a" * 32, ["desk-2/notes"]))
            self.assertIsNone(await once(b"b" * 32, ["pda-9/notes"]))
        run(go())

    def test_a_record_that_cannot_be_read_or_written_opens_nothing(self):
        self.pairing({"pda-9": b"a" * 32})
        record = self.state / "owner_devices.json"

        async def once():
            async with self.live():
                return await self.decides(b"a" * 32)

        async def go():
            for text in ("", "[]", "{", '{"pda-9": 1}', "\xff"):
                record.write_bytes(text.encode("latin-1"))
                with self.subTest(text):
                    self.assertTrue((await once() or "").startswith("denied: "))
                    self.assertEqual(record.read_bytes(), text.encode("latin-1"))                    # left for the owner to see
            record.unlink()
            with mock.patch("hub.ownerdevices.write_file", side_effect=OSError(28, "No space left on device")):
                self.assertTrue((await once() or "").startswith("denied: "))
            self.assertIsNone(await once())
        run(go())


    def test_a_slow_disk_holds_up_the_named_device_and_nobody_else(self):
        """The key is on the disk before the device is in: until then nobody has the right, and nobody else waits for that (hub/storage.py)."""
        async def go():
            key, record = b"a" * 32, self.state / "owner_devices.json"
            self.pairing({"pda-9": key, "desk-2": self.OTHER})
            async with self.live():
                with SlowDisk() as disk:
                    async with Beat() as beat:
                        first = asyncio.ensure_future(self.decides(key))
                        async with asyncio.timeout(PROMPT):
                            while not disk.syncs:
                                await asyncio.sleep(0.01)
                            await self.client("desk-2", self.OTHER, [temp_decl()], app="game")
                        await asyncio.sleep(0.3)
                        self.assertFalse(first.done() or record.exists())
                    self.assertLess(beat.worst, PROMPT)
                    disk.release()
                    self.assertIsNone(await first)
                self.assertEqual(list(json.loads(record.read_text())), ["pda-9"])
        run(go())


class InTheContract(unittest.TestCase):
    def test_the_mark_is_kept_and_a_mistake_is_not_an_open_method(self):
        methods = fragment(CONTRACT)["capabilities"][KIND]["methods"]
        self.assertIs(methods["answer"]["owner_decision"], True)
        self.assertNotIn("owner_decision", methods["list"])
        for wrong in ("owner_decison = true", 'owner_decision = "yes"', "owner_decision = 1"):
            with self.assertRaises(plugins.PluginError, msg=wrong):
                fragment(CONTRACT.replace("owner_decision = true", wrong))


class Setting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="edgeweave-owner-")
        self.addCleanup(tmp.cleanup)
        self.cfg = Path(tmp.name) / "edgeweave.toml"
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_CONFIG": str(self.cfg)})
        p.start()
        self.addCleanup(p.stop)

    def test_nobody_by_default(self):
        self.assertEqual(plugins.owner_apps(), frozenset())

    def test_set_read_and_unset(self):
        self.cfg.write_text('# mine\npermissions = { control = "ask" }\n', encoding="utf-8")
        plugins.set_setting("owner_apps", ["desk-1/notes", "desk-1/helper"])
        self.assertEqual(plugins.owner_apps(), {("desk-1", "notes"), ("desk-1", "helper")})
        self.assertIn('owner_apps = ["desk-1/notes", "desk-1/helper"]', self.cfg.read_text(encoding="utf-8"))
        self.assertIn("# mine", self.cfg.read_text(encoding="utf-8"))
        row = next(r for r in plugins.effective_settings() if r["key"] == "owner_apps")
        self.assertEqual((row["value"], row["source"]), (["desk-1/notes", "desk-1/helper"], "edgeweave.toml"))
        self.assertTrue(plugins.unset_setting("owner_apps"))
        self.assertEqual(plugins.owner_apps(), frozenset())

    def test_a_mistake_is_refused_when_it_is_set(self):
        for bad in ("notes", "desk-1/", "/notes", "desk-1/*", "desk-1/a/b", "desk 1/notes", "desk-1/notes\n"):
            with self.assertRaises(plugins.PluginError, msg=bad):
                plugins.set_setting("owner_apps", [bad])
        self.assertFalse(self.cfg.exists())

    MISTAKES = {                                     # what stands in the file: (who is named, what the sentence about it says)
        'owner_apps = "desk-1/notes"\n': ([], "must be a list"),
        'owner_apps = ""\n': ([], "must be a list"),
        'owner_apps = { "desk-1" = "notes" }\n': ([], "must be a list"),
        "owner_apps = [1]\n": ([], "1 is not <device>/<app id>"),
        'owner_apps = ["notes", "desk-1/notes"]\n': ([("desk-1", "notes")], "'notes' is not <device>/<app id>"),
        'owner_app = ["desk-1/notes"]\n': ([], "did you mean owner_apps?"),
        'something = 1\n': ([], "something: there is no such setting"),
        '[permissions]\ncontrol = "ask"\nowner_apps = ["desk-1/notes"]\n': ([], "below the line [permissions]"),
        '[mine]\nowner_apps = ["desk-1/notes"]\n': ([], "below the line [mine]"),
        '[owner_apps]\ndesk-1 = "notes"\n': ([], "must be a list"),
    }

    def test_a_mistake_in_the_file_names_nobody_and_is_said(self):
        for text, (named, said) in self.MISTAKES.items():
            with self.subTest(text):
                self.cfg.write_text(text, encoding="utf-8")
                self.assertEqual(plugins.owner_apps(), frozenset(named))
                problems = plugins.setting_problems()
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(said, problems[0])
                self.assertEqual(next(r for r in plugins.effective_settings() if r["key"] == "owner_apps")["value"], ["/".join(n) for n in named])
        for text in ("", 'owner_apps = []\n', 'owner_apps = ["desk-1/notes"]\n[permissions]\ncontrol = "ask"\n[a_table_of_a_plugin]\nx = 1\n'):
            self.cfg.write_text(text, encoding="utf-8")
            self.assertEqual(plugins.setting_problems(), [], text)

    def test_a_mistake_does_not_open_a_class(self):
        self.cfg.write_text('[permissions]\ncontrol = "ask"\nowner_apps = ["desk-1/notes"]\n', encoding="utf-8")
        self.assertEqual(plugins.permission_modes()["control"], "ask")
        self.cfg.write_text('[permissions]\ncontrl = "ask"\n', encoding="utf-8")
        with self.assertRaises(plugins.PluginError):
            plugins.permission_modes()

    def test_weave_config_and_the_start_of_the_hub_say_it(self):
        self.cfg.write_text('owner_apps = "desk-1/notes"\n', encoding="utf-8")
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "EDGEWEAVE_LANG": "en"}
        r = subprocess.run([sys.executable, "bin/weave", "config"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("owner_apps: must be a list", r.stdout)
        with tempfile.TemporaryDirectory(prefix="edgeweave-owner-", dir="/var/tmp") as d:
            p = subprocess.Popen([sys.executable, "bin/weave", "hub", "--production", "--state-dir", d], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            try:
                line = p.stderr.readline()                  # the Hub runs, and this is what it says
                self.assertIn("owner_apps: must be a list", line)
                self.assertIsNone(p.poll())
            finally:
                p.terminate()
                p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0)

    def test_the_live_hub_takes_the_setting(self):
        from hub.stack import Stack
        self.cfg.write_text('owner_apps = ["desk-1/notes"]\n', encoding="utf-8")

        async def go():
            with tempfile.TemporaryDirectory(prefix="edgeweave-owner-", dir="/var/tmp") as d:
                stack = await Stack(d, sources=[]).start()
                try:
                    self.assertEqual(stack.hub.policy.owner_apps, {("desk-1", "notes")})
                finally:
                    await stack.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
