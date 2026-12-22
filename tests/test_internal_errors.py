"""An exception that no rule expected is told without its insides: whoever asked gets a number, and the log of the program has the exception under that number."""
import re
import unittest

from hub.client import RpcError
from hub.control import HubControl
from tests.support import ROOT
from tests.support_async import asynctest

RASTER = {"id": "raster", "kind": "raster.text", "spec": {}, "data": {}, "methods": ["render"]}
SECRET = "/home/someone/secret-place"


class InternalErrorTests(unittest.TestCase):
    async def _asked(self, call):
        with self.assertLogs("edgeweave.hub", "ERROR") as log, self.assertRaises(RpcError) as cm:
            await call
        said = str(cm.exception)
        self.assertTrue(said.startswith("internal: "), said)
        for word in ("secret-place", "OSError"):
            self.assertNotIn(word, said)
        self.assertIn(SECRET, "\n".join(log.output))
        self.assertIn(re.search(r"\(([0-9a-f]{8})\)", said)[1], "\n".join(log.output))

    @asynctest
    async def test_an_answer_of_the_hub(self, env):
        control = HubControl(env.hub, [])

        async def apps_list(a):
            raise OSError(SECRET)
        control.m_apps_list = apps_list
        tool = await env.client("tool")
        await self._asked(tool.rpc(tool.hub_id, "hub", "apps_list"))

    @asynctest
    async def test_an_answer_of_a_node(self, env):
        node = await env.client("renderer", [RASTER])

        def serve(source, req):
            raise OSError(SECRET)
        node.rpc_handler = serve
        tool = await env.client("tool")
        await self._asked(tool.rpc(node.node_id, "raster", "render", {"text": "a", "px": 10, "max_width": 100}))

    def test_there_is_one_place_that_says_it(self):
        said = [str(p.relative_to(ROOT)) for d in ("hub", "hostnode", "workbench", "plugins") for p in sorted((ROOT / d).rglob("*.py")) if re.search(r"""["']internal: """, p.read_text("utf-8"))]
        self.assertEqual(said, ["hub/msg.py"])


class FailureTests(unittest.TestCase):
    def test_why_a_device_refused_is_still_told(self):
        """Its text is made for whoever asked (hub/deploy.py: a device that refused, or did not answer)."""
        from hub import msg
        self.assertEqual(msg.internal(msg.Failure("the device is asleep")), "internal: the device is asleep")


if __name__ == "__main__":
    unittest.main()
