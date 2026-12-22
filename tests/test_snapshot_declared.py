"""A screen that does not declare `snapshot` (an image-only screen) cannot be read back: the workbench and hub.deploy never send it the RPC and say
so in plain words; a screen that declares it is read back as before."""
import unittest

from tests.fake_device.node import FakeDevice
from tests.support_deploy import EPAPER, TOKEN, FakeWall
from tests.test_workbench_deploy import WOKE_LUA, WOKE_TOML, Base, WbProd, run


async def add_blind(env, name, **kw):
    """A simulated device whose screen has only `show`."""
    n = FakeDevice(EPAPER, name, TOKEN, **kw)
    n.caps = [dict(c, methods=[m for m in c["methods"] if m != "snapshot"]) if c["kind"] == "display.scene" else c for c in n.caps]
    env.nodes[name] = n
    if not kw.get("deep"):
        await n.connect("127.0.0.1", env.hub.port)
        await env.settle()
    return n


def asked(env, name):
    return [e for e in env.hub.trace.events if e["ev"] == "rpc_request" and e.get("method") == "snapshot" and e.get("target") == name]


class SnapshotOnlyWhereDeclared(Base):
    def test_no_snapshot_is_sent_to_a_screen_that_does_not_declare_it(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                env.repo.show_app("hello", "one")
                await add_blind(env, "blind")
                await env.add_node("e1")
                r = (await t.http.post("/api/deploy/deploy", {"app": "hello", "nodes": ["blind", "e1"], "wait": 8}))[1]
                self.assertTrue(r["ok"], r)
                await t.wb._initial_snapshots()                                # what the 12 s loop does
                await env.call("status", readback=True)
                await env.settle()
                self.assertTrue(asked(env, "e1"))
                self.assertEqual(asked(env, "blind"), [])
                s = await t.state()
                self.assertEqual([(x["readable"], x["ver"] > 0) for x in t.node(s, "e1")["screens"]], [(True, True)])
                self.assertEqual([(x["readable"], x["ver"]) for x in t.node(s, "blind")["screens"]], [(False, 0)])
                ev = {x["node"]: x["evidence"] for x in (await env.status("hello"))["targets"]}
                self.assertTrue(ev["e1"]["sha256"])
                self.assertEqual((ev["blind"]["readback"], ev["blind"]["reason_code"]), ("unavailable", "no_snapshot"))
                self.assertEqual(ev["blind"]["reason"], "This screen cannot be read back")
                zh = (await env.status("hello", lang="zh-TW"))["targets"]
                self.assertEqual(next(x for x in zh if x["node"] == "blind")["evidence"]["reason"], "這個螢幕無法讀回")
        run(go())

    def test_a_sleeping_screen_without_snapshot_is_not_read_on_its_wake_ups(self):
        async def go():
            async with WbProd(wall=FakeWall()) as t:
                env = t.env
                env.repo.commit("napper", "v1", toml=WOKE_TOML, lua=WOKE_LUA % "v1")
                await add_blind(env, "blind", deep=True)
                await env.cycle("blind", "first_boot", wait=0.3)
                self.assertTrue((await env.deploy("napper", ["blind"], wait=0))["ok"])
                await env.cycle("blind", "timer", wait=6.0)                     # the first picture of this install (_capture)
                await env.cycle("blind", "timer", wait=6.0)                     # a later wake-up (_read_wake)
                rec = env.deployer.data["deployments"]["napper"]
                await env.wait_for(lambda: rec["evidence"].get("blind"))
                self.assertEqual(asked(env, "blind"), [])
                self.assertEqual(rec["evidence"]["blind"]["reason_code"], "no_snapshot")
        run(go())


if __name__ == "__main__":
    unittest.main()
