"""A screen that no picture can be made of, or whose picture does not fit into a message, is refused when it is declared: by the Hub, for that capability alone."""
import unittest

import contract
from contract import boardprofile as bp
from i18n import boardtext
from tests.support_async import asynctest, screen_decl, temp_decl


def screen(**spec):
    d = screen_decl()
    d["spec"].update(spec)
    return d


class DeclaredScreenTests(unittest.TestCase):
    @asynctest
    async def test_the_screen_is_refused_and_the_device_stays(self, env):
        for i, spec in enumerate(({"width": 0}, {"palette": []}, {"width": 1100, "height": 1000})):
            c = await env.client("d%d" % i, [screen(**spec), temp_decl()])
            self.assertEqual([x["id"] for x in env.hub.directory.nodes[c.node_id]["caps"]], ["t"], spec)
            r = env.hub.refusals.get("d%d" % i)
            self.assertEqual([x["id"] for x in r["caps"]], ["screen"])
            self.assertIn(["width", "palette", "pixels"][i], r["caps"][0]["reason"])

    @asynctest
    async def test_the_screens_there_are_stay(self, env):
        for i, (w, h) in enumerate(((800, 480), (480, 800), (128, 64), (640, 172), (1200, 825), (1280, 800))):
            c = await env.client("d%d" % i, [screen(width=w, height=h)])
            self.assertEqual(len(env.hub.directory.nodes[c.node_id]["caps"]), 1)

    @asynctest
    async def test_the_largest_screen_can_be_read_back(self, env):
        """The limit is what a message holds: the picture of a screen at the limit, with as many colours as there can be, still arrives."""
        most = contract.load()["capabilities"]["display.scene"]["limits"]
        w, h = 1040, most["pixels"][1] // 1040
        shot = {"width": w, "height": h, "format": "idx8", "palette": ["yellow"] * most["palette"][1], "pixels": b"\1" * (w * h), "node_id": 1 << 60, "boot_id": "f" * 16, "sha256": "f" * 64}
        node = await env.client("d", [screen(width=w, height=h)])

        async def answer(source, req):
            return shot
        node.rpc_handler = answer
        tool = await env.client("tool")
        got = await tool.rpc(node.node_id, "screen", "snapshot", {}, timeout=10)
        self.assertEqual((len(got["pixels"]), len(got["palette"])), (w * h, most["palette"][1]))
        self.assertGreaterEqual(w * h, 1280 * 800)

    def test_a_model_says_in_words_what_is_too_much(self):
        board = {"id": "x", "name": "x", "chip": "none", "capability": [dict(screen(width=0, palette=[]))] + [{"id": "t%d" % i, "kind": "sense.temperature"} for i in range(64)]}
        for c in board["capability"]:
            c.pop("data", None), c.pop("methods", None)
        for lang in ("en", "zh-TW"):
            for row in boardtext.explain_all(bp.validate(board), lang):
                self.assertNotIn("board.problem", row["reason"])
                self.assertNotIn("{", row["reason"])


if __name__ == "__main__":
    unittest.main()
