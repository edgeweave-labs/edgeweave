"""The command line speaks English unless the locale says otherwise: no Chinese string is written into the code of cli/ (texts live in i18n/<lang>/cli.json), and what `weave device` prints
with an English locale holds none. No device, no Hub, no serial port: the commands here only plan, list and fail."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import i18n
from tests.support import ROOT
from tests.test_cli_i18n import clean_env, every_parser
from tests.test_wording import py_strings

CJK = re.compile(r"[　-ヿ㐀-鿿＀-￯]")
SKIP_FILES = {"cli/health.py": "moved to the catalogs by a change of its own"}
ALLOWED = {
    ("cli/device.py", "/* 由 bin/weave device build 產生"): "comment inside the generated C header of a build, not shown to anybody",
    ("cli/describe.py", "。"): "cuts the summary a plugin wrote after its first sentence",
    ("cli/deploy.py", "  %s　%s　%s%s"): "wide spaces between columns, no words",
}


class SourceTests(unittest.TestCase):
    def test_no_chinese_text_is_written_into_the_code_of_the_command_line(self):
        found, used = [], set()
        for p in sorted((ROOT / "cli").glob("*.py")):
            name = "cli/" + p.name
            if name in SKIP_FILES:
                continue
            for s in py_strings(p):
                if CJK.search(s):
                    hit = next((k for k in ALLOWED if k[0] == name and s.startswith(k[1])), None)
                    used.add(hit)
                    if hit is None:
                        found.append("%s: %r" % (name, s[:60]))
        self.assertEqual(found, [], "%d texts to move to i18n/<lang>/cli.json" % len(found))
        self.assertEqual(set(ALLOWED) - used, set(), "entries of the allow-list that nothing needs any more")

    def test_every_device_text_the_code_names_is_in_both_catalogs(self):
        keys = {s for p in (ROOT / "cli").glob("*.py") for s in py_strings(p) if re.fullmatch(r"cli\.device\.\w+(\.\w+)*", s)}
        self.assertGreater(len(keys), 100)
        for lang in i18n.LANGS:
            self.assertEqual(sorted(keys - set(i18n.catalog(lang))), [], lang)
        self.assertEqual([k for k, v in i18n.catalog("en").items() if k.startswith("cli.device.") and CJK.search(v)], [])


class EnglishTests(unittest.TestCase):
    def test_every_help_text_is_english(self):
        with mock.patch.dict(os.environ, clean_env(LANG="en_US.UTF-8"), clear=True):
            from cli import main
            texts = {name: sp.format_help() for name, sp in every_parser(main.parser())}
        self.assertGreater(len(texts), 40)
        self.assertEqual({n: CJK.findall(t)[:5] for n, t in texts.items() if CJK.search(t)}, {})

    def test_device_commands_answer_in_english(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
            fw = Path(tmp) / "state" / "firmware"
            fw.mkdir(parents=True)
            (fw / "latest-x.json").write_text(json.dumps({"board": "x", "version": "v0.0.2", "size": 5}))
            (fw / "latest.json").write_text(json.dumps({"version": "v0.0.1", "size": 5}))
            for i, state in enumerate(("downloading", "failed", "waiting_user", "waiting_battery", "cancelled", "done", "skipped")):
                (fw / ("ota-status-n%d.json" % i)).write_text(json.dumps({"node": "n%d" % i, "board": "x", "version": "v0.0.1", "to": "v0.0.2", "state": state, "received": 1, "total": 2}))
            state, none, port = ["--state-dir", str(Path(tmp) / "state")], str(Path(tmp) / "none.bin"), ["--port", "/dev/null"]
            for args, code in ((["doctor"], None), (["ports"], 0), (["ota", "status", *state], 0), (["build", "nosuch", "--test-values"], 1),
                               (["build", "epd154g", "--test-values", "--sdk-opt", "rm"], 1), (["build", "epd154g", "--test-values", "--rescue"], 1),
                               (["backup", "epd154g", *port], 0), (["flash", "epd154g", *port, "--backup", none], 0), (["flash", "metalio", *port, "--rescue", "--backup", none], 0),
                               (["restore", "epd154g", *port, "--backup", none], 0), (["restore", "epd154g", *port, "--backup", none, "--execute"], 1),
                               (["ota", "publish", "--image", none, "--version", "v0.0.3", *state], 1), (["log", "n1", "--session", *state], 1)):
                r = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), "device", *args], capture_output=True, text=True, cwd=ROOT, timeout=90,
                                   env=clean_env(LANG="en_US.UTF-8", HOME=tmp, EDGEWEAVE_STATE_DIR=str(Path(tmp) / "state")))
                out = r.stdout + r.stderr
                with self.subTest(args=args[:3]):
                    self.assertNotIn("Traceback", out)
                    self.assertTrue(out.strip())
                    if code is not None:
                        self.assertEqual(r.returncode, code, out)
                    self.assertEqual([x for x in out.splitlines() if CJK.search(x)], [])
                    self.assertNotIn("cli.device.", out)                    # a key without a text


if __name__ == "__main__":
    unittest.main()
