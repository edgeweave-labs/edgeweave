"""How large the events of the trace may be (hub/trace.py), and that a page of them always fits into one message (hub/control.py)."""
import json
import tempfile
import unittest
from pathlib import Path

from contract import cbor
from hub.control import HubControl
from hub.trace import FIELD_MAX, TEXT_MAX, Trace
from link import session
from tests.support_async import asynctest


class EventSizeTests(unittest.TestCase):
    def test_a_long_text_is_cut_and_says_how_much_is_gone(self):
        e = Trace().emit("x", args={"value": "a" * (TEXT_MAX + 25)}, why="b" * (TEXT_MAX + 1), short="c" * TEXT_MAX)
        self.assertEqual(e["args"]["value"], "a" * TEXT_MAX + "… (+25)")
        self.assertEqual(e["why"], "b" * TEXT_MAX + "… (+1)")
        self.assertEqual(e["short"], "c" * TEXT_MAX)

    def test_a_key_is_cut_too(self):
        e = Trace().emit("x", args={"k" * 300_000: 1})
        self.assertLess(len(json.dumps(e)), 2 * TEXT_MAX)

    def test_a_field_of_many_small_things_is_left_out_and_a_list_keeps_its_beginning(self):
        many = {"k%d" % i: i for i in range(100_000)}
        e = Trace().emit("x", args=many, nodes=[{"name": "n%d" % i} for i in range(100_000)])
        self.assertEqual(list(e["args"]), ["omitted"])
        self.assertGreater(e["args"]["omitted"], FIELD_MAX)
        self.assertEqual(e["nodes"][:2], [{"name": "n0"}, {"name": "n1"}])
        self.assertLessEqual(len(json.dumps(e["nodes"])), FIELD_MAX)

    def test_a_usual_picture_is_kept_whole(self):
        scene = {"background": "white", "elements": [{"kind": "text", "x": i, "y": i, "color": "black", "text": "line %d" % i, "tier": "small"} for i in range(200)]}
        self.assertEqual(Trace().emit("rpc_request", args={"scene": scene})["args"], {"scene": scene})

    def test_a_number_that_json_does_not_have_is_a_word(self):
        e = Trace().emit("x", args={"v": [float("inf"), float("-inf"), float("nan"), 1.5]})
        self.assertEqual(e["args"]["v"], ["inf", "-inf", "nan", 1.5])

    def test_the_file_has_what_the_memory_has(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            t = Trace(Path(d) / "trace.jsonl")
            t.emit("x", args={"value": "a" * 1_000_000})
            t.close()
            line = (Path(d) / "trace.jsonl").read_text(encoding="utf-8")
        self.assertEqual(json.loads(line), t.events[0])
        self.assertLess(len(line), 2 * TEXT_MAX)


class PageTests(unittest.TestCase):
    @asynctest
    async def test_a_page_of_large_events_fits_into_one_message_and_nothing_is_skipped(self, env):
        control = HubControl(env.hub, [])
        for i in range(60):
            env.trace.emit("big", i=i, a=["x" * 1000] * 40, b=["y" * 1000] * 40)
        tool = await env.client("tool")
        seen, after = [], 0
        while True:
            r = await tool.rpc(tool.hub_id, "hub", "trace_since", {"after": after, "limit": 500, "wait": 0.0})
            if not r["events"]:
                break
            self.assertLess(len(cbor.dumps(r)), session.DEFAULT_MAX_MESSAGE - 1024)
            seen += [e["i"] for e in r["events"] if e["ev"] == "big"]
            after = r["events"][-1]["n"]
        self.assertEqual(seen, list(range(60)))
        control.close()


if __name__ == "__main__":
    unittest.main()
