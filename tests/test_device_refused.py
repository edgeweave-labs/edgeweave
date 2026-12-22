"""A device whose declaration breaks the contract is named, not just dropped (hub/refusals.py): which device, both contract versions, which side needs an update. The rule itself stays
strict. Only a peer that has authenticated can leave a record, the record goes when the device connects properly, and hub.devices `list`, `weave device list|show` show it."""
import asyncio
import contextlib
import io
import json
import shutil
import subprocess
import unittest

import contract
import i18n
from cli import mydevices
from contract import cbor
from hub.client import Client
from hub.refusals import MAX_DEVICES, Refusals, side
from link import message as M
from tests.support import ROOT
from tests.support_async import TOKEN, HubEnv, asynctest, screen_decl, temp_decl
from tests.support_deploy import TOKEN as PROD_TOKEN
from tests.test_hub_devices import DevEnv, conforms, run

HAVE = contract.version()
KEY = bytes(range(32))


class Dev(Client):
    """A client whose manifest can be changed before it is sent (`patch`): firmware of another age, or with a mistake."""
    patch = None

    async def connect(self, host, port, **kw):
        send, T, me = cbor.dumps, self.T, self

        class Sess:
            def __init__(self, s):
                self._s = s

            def __getattr__(self, n):
                return getattr(self._s, n)

            async def send_message(self, raw):
                cmd = M.decode(raw)
                if cmd["cmd"] == "PUBLISH" and cmd["topic"] == T["manifest"]:
                    raw = M.encode_publish(cmd["message_id"], T["manifest"], me.patch if isinstance(me.patch, bytes) else send({**cbor.loads(cmd["payload"]), **(me.patch or {})}))
                await self._s.send_message(raw)
        from link import session
        real = session.initiate

        async def initiate(*a, **k):
            return Sess(await real(*a, **k))
        session.initiate = initiate
        try:
            return await super().connect(host, port, **kw)
        finally:
            session.initiate = real


async def attempt(port, name, patch=None, caps=None, token=TOKEN, key=None):
    """Connect; returns the client, or None when the Hub refused."""
    c = Dev(name, "test-board", caps or [], token, key=key)
    c.patch = patch
    try:
        return await c.connect("127.0.0.1", port, timeout=3)
    except Exception:  # noqa: BLE001  refused in one of several ways (reset, closed, REJECTED)
        return None


class Side(unittest.TestCase):
    def test_which_side_needs_the_update(self):
        self.assertEqual(side({"contract_version": HAVE - 1}, HAVE), "device")
        self.assertEqual(side({}, HAVE), "device")                                  # declared nothing: version 0
        self.assertEqual(side({"contract_version": HAVE + 1}, HAVE), "hub")
        self.assertEqual(side({"contract_version": HAVE}, HAVE), "mistake")
        self.assertEqual(side({"contract_version": "5"}, HAVE), "mistake")          # not a number: nobody is "older"
        self.assertEqual(side(None, HAVE), "mistake")                               # cannot be read at all

    def test_the_record_is_bounded(self):
        r = Refusals(HAVE)
        for i in range(MAX_DEVICES + 10):
            r.device("n%d" % i, {}, "x" * 5000)
        self.assertEqual(len(r.by_name), MAX_DEVICES)
        self.assertIn("n%d" % (MAX_DEVICES + 9), r.by_name)
        self.assertNotIn("n0", r.by_name)
        self.assertLess(len(r.get("n20")["reason"]), 400)
        r.caps("many", {"sdk_version": "s" * 999}, [{"id": "c%d" % i, "kind": "k" * 999, "reason": "y" * 999, "unknown": False} for i in range(500)])
        self.assertLess(len(repr(r.get("many"))), 12000)
        for bad in ("", "x" * 65, "a\nb", None, 7):
            r.device(bad, {}, "x")
        self.assertEqual(set(r.by_name), {n for n in r.by_name if isinstance(n, str) and 0 < len(n) <= 64 and n.isprintable()})


class Hubs(unittest.TestCase):
    @asynctest
    async def test_token_devices(self, env):
        p, r = env.hub.port, env.hub.refusals
        self.assertIsNone(await attempt(p, "old", {"contract_version": 1, "sdk_version": "abc123", "made_up": 1}))
        rec = r.get("old")
        self.assertEqual((rec["what"], rec["update"], rec["declared"], rec["hub"], rec["sdk_version"]), ("device", "device", 1, HAVE, "abc123"))
        self.assertIn("made_up", rec["reason"])
        self.assertGreater(rec["at"], 0)
        self.assertIsNone(await attempt(p, "new", {"contract_version": HAVE + 1, "board": 7}))
        self.assertEqual(r.get("new")["update"], "hub")
        self.assertIsNone(await attempt(p, "same", {"board": 7}))
        self.assertEqual(r.get("same")["update"], "mistake")
        self.assertIsNotNone(await attempt(p, "old"))                               # connects properly: forgotten
        self.assertIsNone(r.get("old"))

    @asynctest
    async def test_a_peer_without_the_token_writes_nothing(self, env):
        self.assertIsNone(await attempt(env.hub.port, "evil", {"made_up": 1}, token="wrong"))
        self.assertIsNone(await attempt(env.hub.port, "evil", {"made_up": 1, "auth": 5}))
        self.assertIsNone(await attempt(env.hub.port, "evil", b"\xff\xff"))
        self.assertEqual(env.hub.refusals.by_name, {})

    def test_hmac_devices_are_named_by_their_key_not_by_what_they_say(self):
        async def go():
            async with HubEnv(self, keys={"pda": KEY}, lan_listen=("127.0.0.1", 0)) as env:
                p, r = env.hub.lan_port, env.hub.refusals
                self.assertIsNone(await attempt(p, "pda", {"made_up": 1}, key=b"z" * 32))    # wrong key
                self.assertIsNone(await attempt(p, "stranger", {"made_up": 1}, key=KEY))     # no key for that name
                self.assertEqual(r.by_name, {})
                self.assertIsNone(await attempt(p, "pda", {"name": "other", "made_up": 1}, key=KEY))
                self.assertEqual(set(r.by_name), {"pda"})
                self.assertIsNone(await attempt(p, "pda", b"\xff\xff", key=KEY))
                self.assertEqual((r.get("pda")["declared"], r.get("pda")["update"]), (None, "mistake"))
                self.assertIsNotNone(await attempt(p, "pda", key=KEY))
                self.assertEqual(r.by_name, {})
        run(go())

    @asynctest
    async def test_a_refused_capability_and_a_refused_new_declaration(self, env):
        bad = dict(temp_decl("t2", topic=5))
        c = await attempt(env.hub.port, "a", {"contract_version": 1}, [temp_decl(), bad])
        rec = env.hub.refusals.get("a")
        self.assertEqual((rec["what"], rec["update"], [(x["id"], x["kind"]) for x in rec["caps"]]), ("caps", "device", [("t2", "sense.temperature")]))
        self.assertEqual([d["id"] for d in env.hub.registry[c.node_id].caps], ["t"])        # as strict as before
        c.patch = None
        m = {"auth": "", "name": "a", "node_id": c.node_id, "boot_id": c.boot_id, "board": "b", "caps": [temp_decl()], "contract_version": HAVE}
        self.assertEqual(await c.publish(c.T["manifest"], cbor.dumps({**m, "made_up": 1})), M.ACK_REJECTED)
        self.assertEqual((env.hub.refusals.get("a")["what"], env.hub.refusals.get("a")["update"]), ("device", "mistake"))
        self.assertEqual(await c.publish(c.T["manifest"], cbor.dumps(m)), M.ACK_ACCEPTED)
        self.assertIsNone(env.hub.refusals.get("a"))
        await c.close()


    @asynctest
    async def test_a_kind_this_hub_does_not_know_is_not_a_mistake_in_the_firmware(self, env):
        r = env.hub.refusals
        odd = {**temp_decl("x", topic=6), "kind": "acme.laser"}
        for ver, want in ((HAVE, "kind"), (HAVE - 1, "device"), (HAVE + 1, "hub")):              # the version comes first when it explains it
            c = await attempt(env.hub.port, "a", {"contract_version": ver}, [temp_decl(), odd])
            rec = r.get("a")
            self.assertEqual((rec["what"], rec["update"], [(x["id"], x["kind"], x["update"]) for x in rec["caps"]]), ("caps", want, [("x", "acme.laser", want)]))
            await c.close()
        # next to a real mistake each capability keeps its own answer, and the record as a whole says that the firmware is wrong
        c = await attempt(env.hub.port, "a", None, [temp_decl(), odd, dict(temp_decl("t2", topic=5))])
        self.assertEqual((r.get("a")["update"], {x["id"]: x["update"] for x in r.get("a")["caps"]}), ("mistake", {"x": "kind", "t2": "mistake"}))
        await c.close()
        # the same id twice is a mistake, whatever the kind; each record keeps the kind that was declared there
        c = await attempt(env.hub.port, "a", None, [temp_decl(), {**odd, "id": "t"}])
        self.assertEqual([(x["id"], x["kind"], x["update"]) for x in r.get("a")["caps"]], [("t", "acme.laser", "mistake")])
        await c.close()


class Shown(unittest.TestCase):
    def test_an_unknown_kind_is_said_in_plain_words_next_to_a_mistake(self):
        import os
        from unittest import mock
        cap = lambda i, k, up: {"id": i, "kind": k, "reason": "r", "update": up}  # noqa: E731
        rec = {"at": 1.0, "what": "caps", "declared": 5, "sdk_version": None, "hub": 5, "update": "kind", "reason": "", "caps": [cap("x", "acme.laser", "kind"), cap("y", "acme.laser", "kind")]}
        for lang, plugin, mistake in (("en", "plugin", "mistake"), ("zh-TW", "外掛", "錯誤")):
            with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": lang}):
                text = mydevices.refused_text({"refused": rec})
                self.assertEqual(text.count("acme.laser"), 1, text)
                self.assertIn(plugin, text)
                self.assertNotIn(mistake, text)
                self.assertNotIn("{", text)
                both = mydevices.refused_text({"refused": {**rec, "update": "mistake", "caps": [*rec["caps"], cap("t2", "sense.temperature", "mistake")]}})
                self.assertIn(text, both)
                self.assertIn(mistake, both)
                self.assertNotIn("sense.temperature", both)
                for x in (rec, {**rec, "update": "mistake", "caps": [*rec["caps"], cap("t2", "sense.temperature", "mistake")]}, {**rec, "what": "device", "update": "hub", "declared": 9, "caps": []},
                          {**rec, "what": "device", "update": "mistake", "declared": None, "caps": []}):
                    self.assertEqual(self.page_text(lang, x), mydevices.refused_text({"refused": x}))            # the Devices page says the same

    def page_text(self, lang, rec):
        """What refusedText of workbench/static/devices.js says, with the catalog of `lang`."""
        cat = i18n.catalog(lang)
        prog = """const window = globalThis.window = {}; const CAT = %s;
            globalThis.T = (k, p) => { if (!(k in CAT)) throw new Error(k); return CAT[k].replace(/\\{(\\w+)\\}/g, (m, x) => p[x]); };
            require(%s); process.stdout.write(JSON.stringify(window.Devs.refusedText(%s)), () => process.exit(0));""" % (json.dumps(cat), json.dumps(str(ROOT / "workbench/static/devices.js")), json.dumps(rec))
        ran = subprocess.run([shutil.which("node") or "node", "-"], input=prog, capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr[-800:])
        return json.loads(ran.stdout)

    def test_the_list_shows_known_and_unknown_refused_devices(self):
        async def go():
            async with DevEnv() as env:
                await env.add_node("e1")
                await env.nodes["e1"].close()
                await env.settle()
                for n in ("e1", "never"):
                    self.assertIsNone(await attempt(env.hub.port, n, {"contract_version": 1, "made_up": 1}, token=PROD_TOKEN))
                r = await env.listing()
                conforms(self, "list", r)
                by = {d["name"]: d for d in r["devices"]}
                self.assertEqual(sorted(by), ["e1", "never"])
                self.assertTrue(by["e1"]["caps"])
                self.assertEqual({d["refused"]["update"] for d in by.values()}, {"device"})
                self.assertEqual((by["never"]["added"], by["never"]["removable"], by["never"]["why_not"], by["never"]["caps"]), (False, False, ["refused"], []))
                self.assertFalse((await env.dev("remove", node="never"))["ok"])
                c = await attempt(env.hub.port, "never", caps=[screen_decl()], token=PROD_TOKEN)
                self.assertIsNone((await env.device("never"))["refused"])
                await c.close()
                self.assertTrue((await env.dev("remove", node="e1"))["ok"])               # removing a device forgets this too
                self.assertIsNone(await env.device("e1"))
        run(go())

    def test_the_command_line_says_it_in_both_languages(self):
        rec = {"at": 1.0, "what": "device", "declared": 1, "sdk_version": "abc123", "hub": 5, "update": "device", "reason": "made_up", "caps": []}
        d = {"name": "never", "label": None, "board": "", "kind": "unknown", "added": False, "online": False, "sleepy": False, "asleep": False, "link": "offline", "last_seen_at": None,
             "next_wake_at": None, "ble": None, "ble_source": None, "ble_manual": None, "ble_problem": None, "battery": None, "firmware": None, "caps": [], "apps": [], "removable": False,
             "why_not": ["refused"], "refused": rec}
        listing = {"devices": [d], "removed": [], "now": 2.0, "retention_days": 30}
        import os
        from cli.report import Report
        from unittest import mock
        for lang, words in (("en", "needs a firmware update"), ("zh-TW", "需要更新韌體")):
            with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": lang}):
                for show in (lambda rep: mydevices._list(rep, listing, 2.0), lambda rep: mydevices._show(rep, d, 2.0)):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        show(Report("device", False))
                    self.assertIn("never", out.getvalue())
                    self.assertIn(words, out.getvalue())
                self.assertIn("made_up", out.getvalue())
                for up, n in (("hub", 9), ("mistake", 5), ("mistake", None)):
                    text = mydevices.refused_text({**d, "refused": {**rec, "update": up, "declared": n}})
                    self.assertNotIn("{", text)
                    self.assertNotIn("dev.refused", text)
                self.assertIn("t2", mydevices.refused_text({**d, "refused": {**rec, "what": "caps", "caps": [{"id": "t2", "kind": "k", "reason": "r", "update": "device"}]}}))


if __name__ == "__main__":
    unittest.main()
