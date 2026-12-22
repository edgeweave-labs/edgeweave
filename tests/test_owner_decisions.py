"""Methods that are the owner's own decision (`owner_decision = true` in a contract): the Hub refuses them to everybody but the owner's tool and the apps the owner named (`owner_apps`), whatever the
mode of the class. A real Hub, a node that offers such a method, and every kind of caller there is."""
import asyncio
import os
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
from hub.perms import APP, DEVICE, DEVICE_APP, HUB, OWNER, OWNER_ONLY, Policy, Subject
from tests.support_async import TOKEN, HubEnv, asynctest
from tests.test_one_planner import run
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
    def test_only_the_owner_and_the_named_app_whatever_the_mode(self):
        named = ("desk-1", "notes")
        yes = [Subject(OWNER, "tool"), Subject(DEVICE_APP, "app:notes@desk-1", answered=True, at=named)]
        no = [Subject(HUB, "hub"), Subject(APP, "app:notes", approved=frozenset({"control"})), Subject(DEVICE, "desk-1"), Subject(DEVICE_APP, "app:notes@desk-1", answered=True),
              Subject(DEVICE_APP, "app:notes@desk-2", answered=True, at=("desk-2", "notes")), Subject(DEVICE_APP, "app:other@desk-1", answered=True, at=("desk-1", "other")), Subject("new", "x", at=named)]
        for mode in ("auto", "ask"):
            p = Policy(["control"], {"control": mode}, [named])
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
