"""Board profile format: the schema (contract/board-profile.schema.json) interpreted by contract/boardprofile.py, the rules
beside it, the status/todo/sources fields, and the documentation examples."""
import copy
import glob
import json
import re
import unittest
from pathlib import Path

import i18n
from contract import boardprofile as bp
from i18n import boardtext
from tests.support import ROOT
from sdk_path import SDK_ROOT  # noqa: E402
from tests.paths import TEST_BOARDS  # noqa: E402

MIN = {"id": "my-board", "name": "My board", "chip": "none",
       "capability": [{"id": "boot", "kind": "input.button", "spec": {"label": "BOOT"}}]}
SCREEN = {"id": "screen", "kind": "display.scene",
          "spec": {"width": 128, "height": 64, "palette": ["white", "black"], "font_tiers": ["small", "medium", "large"],
                   "max_elements": 20, "max_mask_bytes": 1024, "refresh": "fast", "sleepy": False}}


def prof(**kw):
    d = copy.deepcopy(MIN)
    d.update(copy.deepcopy(kw))
    return d


def codes(data):
    return [(p["path"], p["code"]) for p in bp.validate(data)]


class ShippedBoards(unittest.TestCase):
    def test_every_shipped_board_is_valid(self):
        files = sorted(glob.glob(str(TEST_BOARDS / "*.toml")))
        self.assertGreaterEqual(len(files), 8)
        for f in files:
            data, problems = bp.load_and_validate(f)
            self.assertEqual(problems, [], "%s: %s" % (f, [(p["path"], p["code"]) for p in problems]))

    def test_the_schema_is_the_one_interpreted(self):
        schema = json.loads((SDK_ROOT / "contract" / "board-profile.schema.json").read_text(encoding="utf-8"))
        self.assertIs(bp.load_schema() is not None, True)
        self.assertEqual(schema["required"], ["id", "name", "chip", "capability"])
        # change the schema, the validator follows: it is interpreted, not copied
        other = copy.deepcopy(schema)
        other["required"].append("revision")
        self.assertEqual([(p["path"], p["code"]) for p in bp.check_schema(MIN, other, other)], [("revision", "required")])


class SchemaInterpreter(unittest.TestCase):
    def check(self, value, schema, root=None):
        return [(p["path"], p["code"]) for p in bp.check_schema(value, schema, root or schema)]

    def test_each_keyword(self):
        self.assertEqual(self.check("x", {"type": "integer"}), [("", "type")])
        self.assertEqual(self.check(True, {"type": "integer"}), [("", "type")])           # a bool is not a number
        self.assertEqual(self.check(3, {"type": "integer", "minimum": 5}), [("", "min")])
        self.assertEqual(self.check(30, {"type": "integer", "maximum": 5}), [("", "max")])
        self.assertEqual(self.check("a", {"enum": ["b", "c"]}), [("", "enum")])
        self.assertEqual(self.check("ab", {"type": "string", "minLength": 3}), [("", "too_short")])
        self.assertEqual(self.check("abcd", {"type": "string", "maxLength": 3}), [("", "too_long")])
        self.assertEqual(self.check("A", {"type": "string", "pattern": "^[a-z]+$"}), [("", "pattern")])
        self.assertEqual(self.check([], {"type": "array", "minItems": 1}), [("", "min_items")])
        self.assertEqual(self.check([1, "x"], {"type": "array", "items": {"type": "integer"}}), [("[1]", "type")])
        self.assertEqual(self.check({}, {"type": "object", "required": ["a"]}), [("a", "required")])
        self.assertEqual(self.check({"z": 1}, {"type": "object", "additionalProperties": False}), [("z", "unknown_key")])
        self.assertEqual(self.check({"z": "s"}, {"type": "object", "additionalProperties": {"type": "integer"}}), [("z", "type")])
        self.assertEqual(self.check({"x_a": 1, "b": 1}, {"type": "object", "patternProperties": {"^x_": {}}, "additionalProperties": False}),
                         [("b", "unknown_key")])
        self.assertEqual(self.check("s", {"anyOf": [{"type": "integer"}, {"type": "object"}]}), [("", "bad_value")])
        self.assertEqual(self.check(1, {"anyOf": [{"type": "integer"}, {"type": "object"}]}), [])

    def test_ref_is_resolved(self):
        root = {"$defs": {"n": {"type": "integer"}}, "type": "object", "properties": {"a": {"$ref": "#/$defs/n"}}}
        self.assertEqual(self.check({"a": "x"}, root), [("a", "type")])


class Rules(unittest.TestCase):
    def test_a_minimal_profile_is_valid(self):
        self.assertEqual(codes(MIN), [])

    def test_required_and_types(self):
        d = prof()
        del d["name"]
        self.assertEqual(codes(d), [("name", "required")])
        self.assertIn(("flash_mb", "type"), codes(prof(flash_mb="16")))
        self.assertIn(("flash_mb", "min"), codes(prof(flash_mb=-1)))
        self.assertIn(("id", "pattern"), codes(prof(id="Has Space")))
        self.assertIn(("homepage", "pattern"), codes(prof(homepage="ftp://x")))
        self.assertEqual(codes([]), [("", "type")])

    def test_a_misspelled_top_level_key_is_refused_but_x_keys_are_free(self):
        self.assertEqual(codes(prof(flash_mbb=1)), [("flash_mbb", "unknown_key")])
        self.assertEqual(codes(prof(x_my_note="anything", x_table={"a": 1})), [])

    def test_capability_rules(self):
        two = prof(capability=[{"id": "a", "kind": "input.button"}, {"id": "a", "kind": "input.button"}])
        self.assertEqual(codes(two), [("capability[1].id", "duplicate_capability")])
        self.assertEqual(codes(prof(capability=[{"id": "a", "kind": "no.such.kind"}])), [("capability[0].kind", "unknown_kind")])
        self.assertEqual(codes(prof(capability=[{"id": "a", "kind": "hub.control"}])), [("capability[0].kind", "unknown_kind")])   # the Hub's own interface is not a board capability
        self.assertEqual(codes(prof(capability=[])), [("capability", "min_items")])
        self.assertEqual(codes(prof(capability=[{"id": "a", "kind": "input.button", "spec": {"colour": 1}}])), [("capability[0].spec.colour", "unknown_spec_field")])
        self.assertEqual(codes(prof(capability=[{"id": "a", "kind": "input.button", "spec": {"label": 3}}])), [("capability[0].spec.label", "bad_spec_value")])

    def test_a_screen_must_say_everything_about_itself(self):
        self.assertEqual(codes(prof(capability=[SCREEN])), [])
        bad = copy.deepcopy(SCREEN)
        del bad["spec"]["width"]
        self.assertEqual(codes(prof(capability=[bad])), [("capability[0].spec.width", "required")])
        bad = copy.deepcopy(SCREEN)
        bad["spec"]["palette"] = ["white", "mauve"]
        self.assertEqual(codes(prof(capability=[bad])), [("capability[0].spec.palette", "bad_spec_value")])
        touch = {"id": "t", "kind": "input.touch", "spec": {}}
        self.assertTrue(all(c == "required" for _, c in codes(prof(capability=[touch]))))

    def test_pins_and_i2c_scan(self):
        self.assertEqual(codes(prof(pins={"epd": {"cs": 10, "rst": -1, "note": "TCA P0.3"}, "i2c": {"sda": 1, "addr": {"x": 0x20}}})), [])
        self.assertEqual(codes(prof(pins={"epd": {"cs": 1.5}})), [("pins.epd.cs", "bad_value")])
        self.assertEqual(codes(prof(pins={"epd": 4})), [("pins.epd", "type")])
        self.assertEqual(codes(prof(i2c_scan=[{"name": "a", "sda": 1}])), [("i2c_scan[0].scl", "required")])

    def test_status_todo_and_sources(self):
        self.assertEqual(codes(prof(status="draft", todo=["pins.epd.busy"])), [])
        self.assertEqual(codes(prof(status="verified")), [])
        self.assertEqual(codes(prof(status="verified", todo=[])), [])
        self.assertEqual(codes(prof(status="verified", todo=["pins.epd.busy"])), [("status", "verified_with_todo")])
        self.assertEqual(codes(prof(status="done")), [("status", "enum")])
        self.assertEqual(codes(prof(todo="pins.epd.busy")), [("todo", "type")])
        self.assertEqual(codes(prof(todo=[""])), [("todo[0]", "too_short")])
        self.assertEqual(codes(prof(todo=["a", "a"])), [("todo", "duplicate_entries")])
        ok = {"pins.epd.busy": {"doc": "schematic.pdf", "where": "page 7", "confidence": "official"}}
        self.assertEqual(codes(prof(sources=ok)), [])
        self.assertEqual(codes(prof(sources={"x": {"where": "p1"}})), [("sources.x.doc", "required")])
        self.assertEqual(codes(prof(sources={"x": {"doc": "d", "confidence": "sure"}})), [("sources.x.confidence", "enum")])
        self.assertEqual(codes(prof(sources={"x": {"doc": "d", "page": 3}})), [("sources.x.page", "unknown_key")])
        self.assertEqual(codes(prof(sources={"x": "d"})), [("sources.x", "type")])

    def test_effective_status(self):
        self.assertEqual(bp.effective_status({}, "builtin"), "verified")
        self.assertEqual(bp.effective_status({}, "plugin:home"), "verified")
        self.assertEqual(bp.effective_status({}, "mine"), "draft")
        self.assertEqual(bp.effective_status({}, None), "draft")
        self.assertEqual(bp.effective_status({"status": "draft"}, "builtin"), "draft")
        self.assertEqual(bp.effective_status({"status": "verified"}, "mine"), "verified")

    def test_toml_syntax_error_is_a_problem_not_an_exception(self):
        data, probs = bp.parse_toml("id = ")
        self.assertIsNone(data)
        self.assertEqual(probs[0]["code"], "toml_syntax")
        data, probs = bp.load_and_validate("/nonexistent/x.toml")
        self.assertEqual((data, probs[0]["code"]), (None, "unreadable"))


class Sentences(unittest.TestCase):
    def test_every_code_has_a_sentence_in_every_language(self):
        src = (SDK_ROOT / "contract" / "boardprofile.py").read_text(encoding="utf-8")
        found = set(re.findall(r'problem\([^,()]+(?:\([^)]*\))?[^,()]*, "(\w+)"', src)) | set(re.findall(r'problem\("", "(\w+)"', src))
        self.assertGreaterEqual(len(found), 14, found)
        for lang in i18n.LANGS:
            cat = i18n.catalog(lang)
            for code in found:
                self.assertIn("board.problem." + code, cat, (lang, code))

    def test_sentences_are_in_the_callers_language_and_filled_in(self):
        probs = bp.validate(prof(flash_mb="x", status="verified", todo=["a"]))
        en = [boardtext.explain(p, "en") for p in probs]
        zh = [boardtext.explain(p, "zh-TW") for p in probs]
        self.assertEqual(en[0], "Should be a whole number, found text.")
        self.assertEqual(zh[0], "應該是整數，實際是文字。")
        for s in en + zh:
            self.assertNotIn("{", s)
        self.assertNotEqual(en, zh)
        rows = boardtext.explain_all(probs, "en")
        self.assertEqual(sorted(rows[0]), ["code", "path", "reason"])


class ConflictTests(unittest.TestCase):
    BASE = {"id": "x", "name": "X", "chip": "none", "capability": [{"id": "b", "kind": "input.button", "spec": {"label": "A"}}],
            "conflicts": [{"field": "pins.a.b", "claims": [{"doc": "d1", "says": "1"}, {"doc": "d2", "where": "p3", "says": "2"}]}],
            "sources": {"pins.a.b": {"doc": "d1", "confidence": "unknown", "note": "see conflicts"}}}

    def test_a_conflict_must_be_listed_in_todo(self):
        probs = bp.validate(self.BASE)
        self.assertEqual([(p["path"], p["code"]) for p in probs], [("conflicts[0].field", "conflict_not_in_todo")])
        self.assertIn("pins.a.b", boardtext.explain(probs[0], "zh-TW"))
        self.assertEqual(bp.validate({**self.BASE, "todo": ["pins.a.b"]}), [])

    def test_the_shape_of_a_conflict_is_checked(self):
        bad = {**self.BASE, "todo": ["pins.a.b"], "conflicts": [{"field": "f", "claims": [{"doc": "d", "says": "1"}]}, {"claims": []}]}
        paths = sorted(p["path"] for p in bp.validate(bad))
        self.assertIn("conflicts[0].claims", paths)           # needs two claims
        self.assertIn("conflicts[1].field", paths)


class DocumentationExamples(unittest.TestCase):
    """docs/reference/board-profile.md: the examples in it are valid profiles (so the doc and the checker agree)."""

    def test_the_examples_validate(self):
        text = (SDK_ROOT / "docs" / "reference" / "board-profile.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```toml\n(.*?)```", text, re.S)
        full = [b for b in blocks if b.startswith("id ")]
        self.assertEqual(len(full), 2, "the minimal and the draft example")
        for b in full:
            data, probs = bp.parse_toml(b)
            self.assertIsNone(probs[0] if probs else None, b)
            self.assertEqual(bp.validate(data), [], b)
        draft = bp.parse_toml(full[1])[0]
        self.assertEqual((draft["status"], len(draft["todo"])), ("draft", 2))
        self.assertIn("pins.epd.busy", draft["todo"])


if __name__ == "__main__":
    unittest.main()
