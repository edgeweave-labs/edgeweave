"""A screen that no picture can be made of, or whose picture does not fit into a message, is refused when it is declared: by the Hub, for that capability alone."""
import unittest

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
        for i, (w, h) in enumerate(((800, 480), (480, 800), (128, 64), (640, 172), (1000, 1000))):
            c = await env.client("d%d" % i, [screen(width=w, height=h)])
            self.assertEqual(len(env.hub.directory.nodes[c.node_id]["caps"]), 1)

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
