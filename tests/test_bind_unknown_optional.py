"""A device app's optional need whose kind this Hub's contract does not know yet (newer firmware, older Hub) is left unbound with a reason; the app still binds.

Incident 2026-11-30: a device app shipped an optional `net.cellular` need, the Hub's contract had no such kind, and hub.bind answered bad_need, so the whole app could not start.
A required need of an unknown kind is still bad_need: the app cannot work without it.
"""
import tempfile
import types
import unittest

from hub.control import HubControl
from hub.hub import Hub
from hub.trace import Trace
from tests.support_env import TOKEN

APP = {"id": "settings", "version": "0.3", "contract_version": 1}
UNKNOWN = "net.cellular-not-in-this-contract"


def need(name, kind, optional, count="one"):
    return {"name": name, "kind": kind, "count": count, "optional": optional, "where": {}}


class UnknownOptionalNeed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="edgeweave-bindunk-", dir="/var/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.hub = Hub(TOKEN, trace=Trace())
        HubControl(self.hub, self.tmp.name)
        self.ep = types.SimpleNamespace(node_id=7, name="dev")
        self.assertNotIn(UNKNOWN, self.hub.devbind.c["capabilities"])

    def bind(self, needs, own=()):
        return self.hub.devbind.m_bind(self.ep, {"app": APP, "needs": needs, "own": list(own), "perms": {}})

    def test_unknown_optional_need_binds_empty_and_the_reply_says_why(self):
        r = self.bind([need("cell", UNKNOWN, True)])
        self.assertTrue(r["ok"], r)
        self.assertIsNone(r["code"])
        self.assertEqual(r["bindings"], [{"name": "cell", "caps": []}])
        self.assertTrue(any("cell" in s and UNKNOWN in s for s in r["reasons"]), r["reasons"])
        self.assertIn(UNKNOWN, r["message"])

    def test_the_app_is_recorded_as_bound(self):
        self.assertTrue(self.bind([need("cell", UNKNOWN, True)])["ok"])
        self.assertIn(self.ep.node_id, self.hub.devbind.bound)

    def test_other_needs_are_still_bound_alongside(self):
        r = self.bind([need("cell", UNKNOWN, True), need("apps", "sys.apps", False)], own=[{"id": "apps0", "kind": "sys.apps"}])
        self.assertTrue(r["ok"], r)
        by = {b["name"]: b["caps"] for b in r["bindings"]}
        self.assertEqual(by["cell"], [])
        self.assertEqual([c["id"] for c in by["apps"]], ["apps0"])

    def test_own_capability_of_the_unknown_kind_does_not_break_the_bind(self):
        r = self.bind([need("cell", UNKNOWN, True)], own=[{"id": "cell0", "kind": UNKNOWN}])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["bindings"], [{"name": "cell", "caps": []}])

    def test_the_reply_fits_the_contract_result_of_hub_bind(self):
        r = self.bind([need("cell", UNKNOWN, True)])
        mdef = self.hub.devbind.c["capabilities"]["hub.bind"]["methods"]["bind"]
        self.hub.devbind.ck.fields(mdef["result"], r, "result")      # raises when the reply has a field the contract does not allow
        self.assertTrue(r["ok"])

    def test_the_skip_is_traced(self):
        seen = []
        real = self.hub.trace.emit
        self.hub.trace.emit = lambda ev, **kw: (seen.append((ev, kw)), real(ev, **kw))[1]
        self.bind([need("cell", UNKNOWN, True)])
        rows = [kw for ev, kw in seen if ev == "bind" and kw.get("need") == "cell"]
        self.assertTrue(rows, seen)
        self.assertEqual(rows[0].get("bound"), [])
        self.assertTrue(rows[0].get("unknown_kind"), rows[0])

    def test_unknown_required_need_is_still_bad_need(self):
        r = self.bind([need("cell", UNKNOWN, False)])
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "bad_need")
        self.assertNotIn(self.ep.node_id, self.hub.devbind.bound)

    def test_a_bad_count_is_bad_need_even_when_optional(self):
        r = self.bind([need("cell", UNKNOWN, True, count="some")])
        self.assertEqual(r["code"], "bad_need")
        r = self.bind([need("key", "input.button", True, count="some")])
        self.assertEqual(r["code"], "bad_need")


if __name__ == "__main__":
    unittest.main()
