"""An exception that no rule expected is told without its insides: whoever asked gets a number, and the log of the program has the exception under that number."""
import builtins
import importlib
import re
import unittest

from hub import msg
from hub.apphost import AppError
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

    @asynctest
    async def test_an_error_written_for_people_goes_out_in_its_own_words(self, env):
        control = HubControl(env.hub, [])

        async def apps_list(a):
            raise AppError(msg.T("app.need_kind", name="u", kind="usage.ai"))
        control.m_apps_list = apps_list
        tool = await env.client("tool")
        with self.assertNoLogs("edgeweave.hub", "ERROR"), self.assertRaises(RpcError) as cm:
            await tool.rpc(tool.hub_id, "hub", "apps_list")
        self.assertIn("usage.ai", str(cm.exception))
        self.assertNotIn("AppError", str(cm.exception))

    def test_an_error_with_a_sentence_from_the_catalog_says_that_it_is_one(self):
        """msg.internal() passes on the text of a msg.Worded and of nothing else. So a class that is raised with a sentence of the catalog is a msg.Worded."""
        found = {}
        for d in ("hub", "plugins"):
            for p in sorted((ROOT / d).glob("*.py")):
                for m in re.finditer(r"raise (\w+)\((?:msg\.[MT]|_m|T)\(", p.read_text("utf-8")):
                    if not hasattr(builtins, m[1]):                                    # those of a program that does not start
                        found.setdefault(m[1], "%s.%s" % (d, p.stem))
        self.assertGreater(len(found), 5)
        for name, module in found.items():
            cls = getattr(importlib.import_module(module), name)
            self.assertTrue(issubclass(cls, msg.Worded), "%s of %s" % (name, module))

    def test_there_is_one_place_that_says_it(self):
        said = [str(p.relative_to(ROOT)) for d in ("hub", "hostnode", "workbench", "plugins") for p in sorted((ROOT / d).rglob("*.py")) if re.search(r"""["']internal: """, p.read_text("utf-8"))]
        self.assertEqual(said, ["hub/msg.py"])


class FailureTests(unittest.TestCase):
    def test_the_chat_and_the_model_research_do_not_print_an_exception(self):
        """What they say goes to a page. The guards (guard.py) answer the agent, inside its sandbox."""
        said = [str(p.relative_to(ROOT)) for d in ("boardai", "vibe") for p in sorted((ROOT / d).glob("*.py")) if "type(e).__name__" in p.read_text("utf-8")]
        self.assertEqual(said, ["boardai/guard.py", "vibe/guard.py"])

    def test_why_a_device_refused_is_still_told(self):
        """Its text is made for whoever asked (hub/deploy.py: a device that refused, or did not answer)."""
        self.assertEqual(msg.internal(msg.Failure("the device is asleep")), "internal: the device is asleep")


if __name__ == "__main__":
    unittest.main()
