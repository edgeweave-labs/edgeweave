"""docs/reference/cli.md lists every command and every verb of the real argument parser, and none that is gone."""
import argparse
import re
import unittest

from cli import main
from tests.support import ROOT

DOC = ROOT / "docs" / "reference" / "cli.md"


def verbs(parser):
    """{name: its parser} of the sub-commands."""
    return next((dict(a.choices) for a in parser._actions if isinstance(a, argparse._SubParsersAction)), {})


def sections(text):
    """[(heading, the code spans of heading and body)]; code blocks are examples, not the reference."""
    text = re.sub(r"^```.*?^```$", "", text, flags=re.S | re.M)
    out = []
    for part in re.split(r"^(?=#{2,3} )", text, flags=re.M):
        head = part.split("\n", 1)[0]
        out.append((head, re.findall(r"`([^`\n]+)`", part.replace("\\|", "|"))))
    return out


def names(span, word):
    return re.search(r"(?<![\w./=-])%s(?![\w./=-])" % re.escape(word), span) is not None


def undocumented(parser, text):
    secs, out = sections(text), []
    for cmd, p in verbs(parser).items():
        mine = [spans for head, spans in secs if re.search(r"`weave %s\b(?!-)" % re.escape(cmd), head)]
        if not mine:
            out.append("weave " + cmd)
            continue
        out += ["weave %s %s" % (cmd, v) for v in verbs(p) if not any(names(s, v) for spans in mine for s in spans)]
    return out


class CliReferenceTests(unittest.TestCase):
    def test_every_command_and_verb_is_in_the_reference(self):
        self.assertEqual(undocumented(main.parser(), DOC.read_text(encoding="utf-8")), [])

    def test_the_check_notices_a_missing_command_and_a_missing_verb(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertEqual(undocumented(main.parser(), text.replace("### `weave doctor`", "### Doctor")), ["weave doctor"])
        self.assertEqual(undocumented(main.parser(), text.replace("| `ports` |", "| |")), ["weave device ports"])

    def test_the_table_of_device_verbs_has_no_verb_that_is_gone(self):
        text = DOC.read_text(encoding="utf-8")
        table = text.split("### `weave device`", 1)[1].split("\n### ", 1)[0]
        rows = [r.split("|")[1] for r in table.replace("\\|", "/").splitlines() if r.startswith("| `")]
        listed = {s.split()[0] for r in rows for s in re.findall(r"`([^`]+)`", r)}
        self.assertEqual(listed, set(verbs(verbs(main.parser())["device"])))

    def test_the_options_of_the_program_are_there(self):
        text = DOC.read_text(encoding="utf-8")
        for a in main.parser()._actions:
            for o in a.option_strings:
                if o.startswith("--") and o != "--help":
                    self.assertTrue(any(s in text for s in ("`%s`" % o, "`%s PATH`" % o, "`weave %s`" % o)), o)


if __name__ == "__main__":
    unittest.main()
