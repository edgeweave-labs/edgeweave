"""weave board list | validate | import | verify, my models (boards_dir) and the folders that are searched for boards."""
import contextlib
import http.server
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import plugins
from cli import main as cli_main
from contract import boardlib
from plugins import library
from plugins import sources
from plugins.library import board_path, load_board
from tests.support import ROOT
from tests.paths import TEST_BOARDS  # noqa: E402

GOOD = '''# my board
id   = "my-test-board"
name = "My test board"
chip = "none"
status = "verified"   # the importer must not trust this
todo = ["pins.epd.busy"]

[[capability]]
id   = "boot"
kind = "input.button"
  [capability.spec]
  label = "BOOT"
'''
CLEAN = GOOD.replace('todo = ["pins.epd.busy"]\n', "")


def weave(*argv, lang="en"):
    """(exit code, stdout, stderr) of `weave <argv>` with the language given by EDGEWEAVE_LANG."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": lang}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli_main.main(list(argv))
        except SystemExit as e:                       # argparse errors
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-boards-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mine = self.tmp / "my-models"                           # does not exist yet: the first import creates it
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_BOARDS_DIR": str(self.mine)})
        p.start()
        self.addCleanup(p.stop)
        self.src = self.tmp / "in.toml"
        self.src.write_text(GOOD, encoding="utf-8")


class Folders(Case):
    def test_my_models_come_last_and_only_when_the_folder_exists(self):
        self.assertEqual(sources.board_sources()[0][1], "builtin")
        self.assertEqual({o for _, o in sources.board_sources()}, {"builtin", "pack:boards"})     # the platform's own boards/, and the folder of the `boards` setting (here the fixtures)
        self.mine.mkdir()
        self.assertEqual(sources.board_sources()[-1], (self.mine, "mine"))
        self.assertEqual(sources.board_dirs()[0], ROOT / "boards")
        self.assertEqual(sources.board_dirs()[-1], self.mine)

    def test_a_model_in_my_folder_is_found_by_the_simulator(self):
        self.mine.mkdir()
        (self.mine / "my-test-board.toml").write_text(CLEAN, encoding="utf-8")
        self.assertEqual(board_path("my-test-board"), self.mine / "my-test-board.toml")
        self.assertEqual(load_board("my-test-board")["name"], "My test board")

    def test_a_model_that_was_called_like_the_file_of_a_pack_does_not_hide_the_others(self):
        self.mine.mkdir()
        (self.mine / "my-test-board.toml").write_text(CLEAN, encoding="utf-8")
        (self.mine / "board.toml").write_text(CLEAN.replace('"my-test-board"', '"board"'), encoding="utf-8")
        self.assertEqual(board_path("my-test-board"), self.mine / "my-test-board.toml")
        self.src.write_text(CLEAN, encoding="utf-8")
        rc, _, err = weave("board", "import", str(self.src), "--id", "board")
        self.assertNotEqual(rc, 0)
        self.assertIn("Choose another id", err)

    def test_a_model_that_a_device_names_is_looked_up_and_not_opened_as_a_file(self):
        """A person may type a path; what a device calls itself is only ever an id."""
        from hub.deploy import Deployer
        self.src.write_text(CLEAN.replace('chip = "none"', 'chip = "host"'), encoding="utf-8")
        self.assertEqual(load_board(str(self.src))["chip"], "host")
        hub_side = mock.Mock(_service_boards={})
        self.assertFalse(Deployer._is_service_board(hub_side, str(self.src)))
        self.assertTrue(Deployer._is_service_board(hub_side, "host-services"))

    def test_the_setting_is_in_weave_config(self):
        self.assertEqual(plugins.boards_dir(), self.mine)
        row = next(r for r in plugins.effective_settings() if r["key"] == "boards_dir")
        self.assertEqual((row["value"], row["source"]), (str(self.mine), "environment variable EDGEWEAVE_BOARDS_DIR"))

    def test_first_folder_wins_and_the_other_is_shown_as_hidden(self):
        self.mine.mkdir()
        (self.mine / "copy.toml").write_text(CLEAN.replace("my-test-board", "sim-mono-128x64"), encoding="utf-8")
        rows = [r for r in library.list_models() if r["id"] == "sim-mono-128x64"]
        self.assertEqual([(r["origin"], r["shadowed"], r["shadowed_by"]) for r in rows], [("builtin", False, None), ("mine", True, "builtin")])
        rc, out, _ = weave("board", "list")
        self.assertIn("hidden: the same id comes first in Built-in", out)

    def test_a_broken_file_in_my_folder_does_not_break_listing_or_the_other_checks(self):
        self.mine.mkdir()
        (self.mine / "broken.toml").write_text("id = ", encoding="utf-8")
        rows = library.list_models()
        bad = [r for r in rows if r["origin"] == "mine"][0]
        self.assertEqual((bad["id"], bad["valid"]), ("broken", False))


class List(Case):
    def test_list_shows_origin_status_and_todo_in_both_languages(self):
        self.src.write_text(GOOD.replace('status = "verified"   # the importer must not trust this\n', ""), encoding="utf-8")
        self.assertEqual(weave("board", "import", str(self.src))[0], 0)
        rc, out, _ = weave("board", "list")
        self.assertEqual(rc, 0)
        self.assertIn("my-test-board", out)
        self.assertIn("My models", out)
        self.assertIn("Draft", out)
        self.assertIn("1 to confirm", out)
        self.assertIn("Built-in", out)
        self.assertIn("Board pack: boards", out)               # a model that comes from a board pack says so (never "Built-in")
        self.assertNotRegex(out, r"seeed-reterminal-e1002 .*Built-in")
        rc, out, _ = weave("board", "list", lang="zh-TW")
        self.assertIn("我的型號", out)
        self.assertIn("草稿", out)
        self.assertIn("1 項待確認", out)

    def test_list_json(self):
        rc, out, _ = weave("board", "list", "--json")
        d = json.loads(out)
        self.assertEqual(rc, 0)
        self.assertEqual(d["boards_dir"], str(self.mine))
        self.assertEqual(sorted(d["models"][0]), sorted(set(d["models"][0])))
        self.assertTrue(all(m["origin"] in ("builtin", "pack:boards") for m in d["models"]))
        self.assertEqual({m["id"]: m["origin"] for m in d["models"]}["seeed-reterminal-e1002"], "pack:boards")
        self.assertTrue(all(m["valid"] for m in d["models"]))


class Validate(Case):
    def test_valid_file(self):
        self.src.write_text(CLEAN, encoding="utf-8")
        rc, out, _ = weave("board", "validate", str(self.src))
        self.assertEqual(rc, 0)
        self.assertIn("valid. Model my-test-board", out)

    def test_invalid_file_says_where_and_why_in_the_users_language(self):
        self.src.write_text(CLEAN.replace('kind = "input.button"', 'kind = "input.buton"').replace('chip = "none"\n', ""), encoding="utf-8")
        rc, out, _ = weave("board", "validate", str(self.src))
        self.assertEqual(rc, 1)
        self.assertIn("chip: This required field is missing.", out)
        self.assertIn("capability[0].kind: There is no capability kind named input.buton", out)
        rc, out, _ = weave("board", "validate", str(self.src), lang="zh-TW")
        self.assertIn("chip：缺少必填欄位。", out)

    def test_json_output_has_codes_and_sentences(self):
        self.src.write_text("id = ", encoding="utf-8")
        rc, out, _ = weave("board", "validate", str(self.src), "--json")
        d = json.loads(out)
        self.assertEqual((rc, d["ok"], d["problems"][0]["code"]), (1, False, "toml_syntax"))
        self.assertTrue(d["problems"][0]["reason"].startswith("The file is not valid TOML"))

    def test_verified_with_todo_is_refused(self):
        rc, out, _ = weave("board", "validate", str(self.src))               # GOOD says verified and has a todo
        self.assertEqual(rc, 1)
        self.assertIn("status: A verified model cannot have fields left to confirm (1 in todo).", out)


class Import(Case):
    def test_import_saves_a_draft_even_when_the_file_says_verified(self):
        rc, out, err = weave("board", "import", str(self.src))
        self.assertEqual(rc, 1, (out, err))                                  # verified + todo is invalid: nothing was written
        self.assertFalse(self.mine.exists())
        self.src.write_text(CLEAN, encoding="utf-8")                          # valid, says verified, no todo
        rc, out, _ = weave("board", "import", str(self.src))
        self.assertEqual(rc, 0)
        dest = self.mine / "my-test-board.toml"
        self.assertIn("Imported my-test-board as a draft", out)
        text = dest.read_text(encoding="utf-8")
        self.assertIn('status = "draft"', text)
        self.assertNotIn("verified", text)
        self.assertIn("# my board", text)                                     # comments survive
        self.assertEqual(library.find_model("my-test-board")[0]["status"], "draft")

    def test_trust_status_keeps_verified_only_for_a_clean_file(self):
        self.src.write_text(CLEAN, encoding="utf-8")
        rc, out, _ = weave("board", "import", str(self.src), "--trust-status")
        self.assertEqual(rc, 0)
        self.assertEqual(library.find_model("my-test-board")[0]["status"], "verified")

    def test_a_draft_with_todo_is_imported_and_told_what_to_do_next(self):
        self.src.write_text(GOOD.replace('status = "verified"   # the importer must not trust this\n', ""), encoding="utf-8")
        rc, out, _ = weave("board", "import", str(self.src))
        self.assertEqual(rc, 0)
        self.assertIn("1 field(s) are still to confirm", out)
        self.assertIn("weave board verify my-test-board", out)

    def test_existing_id_needs_force(self):
        self.src.write_text(CLEAN, encoding="utf-8")
        self.assertEqual(weave("board", "import", str(self.src))[0], 0)
        rc, _, err = weave("board", "import", str(self.src))
        self.assertEqual(rc, 1)
        self.assertIn("already have a model with the id my-test-board", err)
        rc, out, _ = weave("board", "import", str(self.src), "--force")
        self.assertEqual(rc, 0)
        self.assertIn("Replaced my-test-board", out)

    def test_a_platform_id_cannot_be_taken(self):
        self.src.write_text(CLEAN.replace("my-test-board", "sim-mono-128x64"), encoding="utf-8")
        rc, _, err = weave("board", "import", str(self.src), "--force")
        self.assertEqual(rc, 1)
        self.assertIn("belongs to a model that ships with the platform", err)
        self.assertFalse(self.mine.exists())

    def test_id_option_renames_and_unsafe_ids_are_refused(self):
        self.src.write_text(CLEAN, encoding="utf-8")
        self.assertEqual(weave("board", "import", str(self.src), "--id", "renamed-board")[0], 0)
        self.assertEqual(library.find_model("renamed-board")[1]["id"], "renamed-board")
        self.assertTrue((self.mine / "renamed-board.toml").exists())
        for bad in ("../evil", "UPPER", "a b", ""):
            if bad == "":
                continue
            rc, _, err = weave("board", "import", str(self.src), "--id", bad)
            self.assertEqual(rc, 2, bad)
            self.assertIn("is not allowed", err)
        self.assertEqual(sorted(p.name for p in self.mine.iterdir()), ["renamed-board.toml"])       # nothing written outside, no temp files

    def test_missing_file_and_wrong_scheme(self):
        rc, _, err = weave("board", "import", str(self.tmp / "nope.toml"))
        self.assertEqual(rc, 2)
        self.assertIn("could not be fetched", err)
        for url in ("file:///etc/passwd", "ftp://example.com/x.toml"):
            rc, _, err = weave("board", "import", url)
            self.assertEqual(rc, 2, url)
            self.assertIn("only public http or https addresses", err)

    def test_import_error_language(self):
        rc, _, err = weave("board", "import", "ftp://example.com/x.toml", lang="zh-TW")
        self.assertIn("錯誤：不能抓這個網址", err)

    def test_json_output(self):
        self.src.write_text(CLEAN, encoding="utf-8")
        rc, out, _ = weave("board", "import", str(self.src), "--json")
        d = json.loads(out)
        self.assertEqual((rc, d["ok"], d["id"], d["status"], d["replaced"]), (0, True, "my-test-board", "draft", False))
        rc, _, err = weave("board", "import", str(self.src), "--json")
        d = json.loads(err)
        self.assertEqual((rc, d["ok"], d["code"]), (1, False, "exists"))

    def test_too_big_file(self):
        self.src.write_text(CLEAN + "# " + "x" * (boardlib.MAX_BYTES + 10) + "\n", encoding="utf-8")
        rc, _, err = weave("board", "import", str(self.src))
        self.assertEqual(rc, 2)
        self.assertIn("too big", err)


class Handler(http.server.BaseHTTPRequestHandler):
    body = b""
    status = 200

    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok.toml")
            self.end_headers()
            return
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


class FromLink(Case):
    def serve(self, body, status=200):
        h = type("H", (Handler,), {"body": body, "status": status})
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(5)))
        return "http://127.0.0.1:%d" % srv.server_address[1]

    def allow_loopback(self, base):
        port = int(base.rsplit(":", 1)[1])
        return mock.patch("cli.fetch.check_url", lambda url, resolve=None: ("127.0.0.1", port, ["127.0.0.1"]))

    def test_the_default_refuses_private_addresses(self):
        base = self.serve(CLEAN.encode())
        rc, _, err = weave("board", "import", base + "/ok.toml")
        self.assertEqual(rc, 2)
        self.assertIn("only public http or https addresses", err)
        self.assertFalse(self.mine.exists())

    def test_import_from_a_link(self):
        base = self.serve(CLEAN.encode())
        with self.allow_loopback(base):
            rc, out, _ = weave("board", "import", base + "/ok.toml")
            self.assertEqual(rc, 0, out)
            self.assertEqual(library.find_model("my-test-board")[0]["status"], "draft")
            rc, out, _ = weave("board", "import", base + "/redirect", "--force")
            self.assertEqual(rc, 0, out)

    def test_a_big_answer_is_cut_off(self):
        base = self.serve(b"# " + b"x" * (boardlib.MAX_BYTES + 100))
        with self.allow_loopback(base):
            rc, _, err = weave("board", "import", base + "/big.toml")
        self.assertEqual(rc, 2)
        self.assertIn("too big", err)

    def test_http_error_and_invalid_content(self):
        base = self.serve(b"nope", status=404)
        with self.allow_loopback(base):
            rc, _, err = weave("board", "import", base + "/x.toml")
        self.assertEqual(rc, 2)
        self.assertIn("HTTP 404", err)
        base = self.serve(b"<html>not toml</html>")
        with self.allow_loopback(base):
            rc, _, err = weave("board", "import", base + "/x.toml")
        self.assertEqual(rc, 1)
        self.assertIn("The file is not valid TOML", err)
        self.assertFalse(self.mine.exists())


class Verify(Case):
    def test_verify_needs_a_valid_file_and_an_empty_todo(self):
        self.src.write_text(GOOD.replace('status = "verified"   # the importer must not trust this\n', ""), encoding="utf-8")
        weave("board", "import", str(self.src))
        rc, _, err = weave("board", "verify", "my-test-board")
        self.assertEqual(rc, 1)
        self.assertIn("still has 1 field(s) to confirm", err)
        self.assertEqual(library.find_model("my-test-board")[0]["status"], "draft")
        dest = self.mine / "my-test-board.toml"
        dest.write_text(dest.read_text(encoding="utf-8").replace('todo = ["pins.epd.busy"]\n', ""), encoding="utf-8")
        rc, out, _ = weave("board", "verify", "my-test-board")
        self.assertEqual(rc, 0)
        self.assertIn("my-test-board is verified now", out)
        text = dest.read_text(encoding="utf-8")
        self.assertIn('status = "verified"', text)
        self.assertIn("# my board", text)
        self.assertEqual(text.count("status"), 1)
        self.assertEqual(library.find_model("my-test-board")[0]["status"], "verified")

    def test_only_my_models_can_be_verified_and_unknown_ids_are_reported(self):
        rc, _, err = weave("board", "verify", "sim-mono-128x64")
        self.assertEqual(rc, 1)
        self.assertIn("not one of your models", err)
        rc, _, err = weave("board", "verify", "nope")
        self.assertEqual(rc, 2)
        self.assertIn("no model with the id nope", err)

    def test_verify_adds_the_status_line_when_the_file_has_none(self):
        self.mine.mkdir()
        dest = self.mine / "my-test-board.toml"
        dest.write_text(CLEAN.replace('status = "verified"   # the importer must not trust this\n', ""), encoding="utf-8")
        self.assertEqual(weave("board", "verify", "my-test-board")[0], 0)
        self.assertEqual(library.find_model("my-test-board")[1]["status"], "verified")


class SetTopLevel(unittest.TestCase):
    def test_replace_keeps_the_comment_and_insert_goes_before_the_first_table(self):
        t = 'id = "a"\nstatus = "draft"   # note\n\n[x]\nstatus = "inner"\n'
        self.assertEqual(boardlib.set_top_level(t, "status", '"verified"'), 'id = "a"\nstatus = "verified"   # note\n\n[x]\nstatus = "inner"\n')
        self.assertEqual(boardlib.set_top_level('id = "a"\n\n[x]\ny = 1\n', "status", '"draft"'), 'id = "a"\nstatus = "draft"\n\n[x]\ny = 1\n')


class Help(unittest.TestCase):
    def test_help_comes_from_the_catalog_in_both_languages(self):
        for lang, word in (("en", "Model library"), ("zh-TW", "型號庫")):
            with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": lang}):
                text = cli_main.parser().format_help()
                sub = [a for a in cli_main.parser()._subparsers._group_actions[0].choices["board"]._subparsers._group_actions[0].choices]
            self.assertIn(word, text)
            self.assertEqual(sorted(sub), ["generate", "import", "list", "validate", "verify"])


if __name__ == "__main__":
    unittest.main()
