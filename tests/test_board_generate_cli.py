"""`weave board generate` in both languages with the fake agent: progress on stderr, the summary, JSON, the exit codes."""
import argparse
import contextlib
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from cli import boards
from tests.support import ROOT, build
from tests.support_boardai import GOOD_CALL, PY, WIKI, BoardAiCase, test_config


def weave(*args, **env):
    e = {k: v for k, v in os.environ.items() if k not in ("LANG", "LC_ALL", "LC_MESSAGES", "EDGEWEAVE_LANG")}
    e.update(env)
    return subprocess.run([str(ROOT / "bin" / "weave"), *args], capture_output=True, text=True, env=e, cwd=ROOT)


class Generate(BoardAiCase):
    @classmethod
    def setUpClass(cls):
        build("build/libweave_scene.so")

    def cli(self, *argv, lang="en", cfg=None):
        p = argparse.ArgumentParser()
        boards.add_parser(p.add_subparsers(dest="cmd"))
        a = p.parse_args(["board", "generate", *argv])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": lang}), mock.patch("vibe.config.load", return_value=cfg or test_config()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = boards.run(a)
        return rc, out.getvalue(), err.getvalue()

    def test_a_link_is_enough_and_the_words_follow_the_language(self):
        self.script(GOOD_CALL)
        rc, out, err = self.cli(WIKI)
        self.assertEqual(rc, 0, err)
        self.assertIn("Saved acme-epaper-2-9 as a draft: ", out)
        self.assertIn("2 document(s) read.", out)
        self.assertIn("Revision V1.1. 11 of 11 fields have a source. 0 to confirm.", out)
        self.assertIn("The test screen draws on the simulated board (296 x 128).", out)
        self.assertIn("Reading " + WIKI, err)
        self.assertIn("Searching: ACME ePaper 2.9 datasheet", err)
        self.assertIn("Done: acme-epaper-2-9", err)
        self.assertTrue((self.mine / "acme-epaper-2-9.toml").exists())

    def test_traditional_chinese(self):
        self.script(GOOD_CALL)
        rc, out, err = self.cli("ACME ePaper 2.9", WIKI, lang="zh-TW")
        self.assertEqual(rc, 0, err)
        self.assertIn("已存成草稿 acme-epaper-2-9：", out)
        self.assertIn("讀了 2 份文件。", out)
        self.assertIn("正在讀 " + WIKI, err)
        self.assertIn("版次 V1.1。", out)

    def test_name_words_and_links_are_told_apart_and_the_name_option_wins(self):
        self.script(GOOD_CALL)
        self.assertEqual(boards.split_items(["Acme", "ePaper", WIKI, "ftp://x/y"]), ("Acme ePaper", [WIKI, "ftp://x/y"]))
        self.assertEqual(boards.split_items(["Acme", WIKI], name="Other"), ("Other", [WIKI]))
        rc, out, err = self.cli("--name", "My board", "--id", "my-board", WIKI)
        self.assertEqual(rc, 0, err)
        self.assertIn("Saved my-board as a draft", out)

    def test_json_keeps_the_machine_fields(self):
        self.script([{"write_fixture": "partial.toml"}, {"result": "done"}])
        p = argparse.ArgumentParser()
        boards.add_parser(p.add_subparsers(dest="cmd"))
        a = p.parse_args(["board", "generate", WIKI, "--json"])
        out = io.StringIO()
        with mock.patch("vibe.config.load", return_value=test_config()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = boards.run(a)
        d = json.loads(out.getvalue())
        self.assertEqual((rc, d["ok"], d["id"], d["status"], d["revision_uncertain"], d["conflicts"]), (0, True, "acme-epaper-2-9", "draft", True, 1))
        self.assertIn("revision", d["todo"])

    def test_failures_exit_with_a_plain_sentence(self):
        self.script([{"error": "overloaded"}])
        rc, out, err = self.cli(WIKI)
        self.assertEqual(rc, 1)
        self.assertIn("No model was saved.", err)
        self.assertIn("The AI stopped with an error: overloaded", err)
        self.script([{"write_fixture": "invalid.toml"}, {"result": "x"}])
        rc, out, err = self.cli(WIKI, cfg=test_config(max_fix_attempts=0), lang="zh-TW")
        self.assertEqual(rc, 1)
        self.assertIn("沒有存下任何型號。", err)
        self.assertIn("capability[0].kind", err)
        self.assertIn("沒做完的文字在這裡：", err)

    def test_input_refusals_exit_2(self):
        for argv, text in (((), "Give the board's name and at least one link or file."), (("http://127.0.0.1/x",), "inside your own network")):
            rc, out, err = self.cli(*argv)
            self.assertEqual(rc, 2)
            self.assertIn(text, err)
        rc, out, err = self.cli(WIKI, "--file", str(self.tmp / "missing.pdf"))
        self.assertEqual(rc, 2)

    def test_files_are_read_from_disk(self):
        f = self.tmp / "sch v1.1.txt"
        f.write_text("schematic")
        self.script([{"read": "uploads/sch_v1.1.txt"}, {"write_fixture": "complete.toml"}, {"result": "ok"}])
        rc, out, err = self.cli("ACME", "--file", str(f))
        self.assertEqual(rc, 0, err)
        self.assertIn("Reading the file sch_v1.1.txt", err)

    def test_the_real_command_line_has_the_verb(self):
        r = weave("board", "generate", "--help", EDGEWEAVE_LANG="en")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--file FILE", r.stdout)
        self.assertIn("enough", r.stdout)
        r = weave("board", "generate", "http://127.0.0.1/x", EDGEWEAVE_LANG="zh-TW", EDGEWEAVE_BOARDS_DIR=str(self.mine))
        self.assertEqual(r.returncode, 2)
        self.assertIn("你自己網路裡的位址", r.stderr)


if __name__ == "__main__":
    unittest.main()
