"""The command line speaks English unless the locale says otherwise: no Chinese string is written into the code of cli/ (texts live in i18n/<lang>/cli.json) or into the Hub modules whose
sentences reach a person through it (i18n/<lang>/hub.json, hub/msg.py), and what `weave device` prints with an English locale holds none. No device, no Hub, no serial port: the commands here only plan, list and fail."""
import ast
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

# Hub modules whose sentences reach a person. Left out: arguments of `trace.emit(...)`, and these functions with the reason.
HUB_FILES = ("auth.py", "client.py", "molt_release.py", "settingsdecl.py", "apphost.py", "apppack.py", "crashdecode.py")
HUB_SKIP = {
    ("auth.py", "_gave_up"): "why a peer was refused, for the trace",
    ("auth.py", "hub_handshake"): "why a peer was refused, for the trace",
    ("client.py", "_serve_rpc"): "RPC protocol error",
    ("apphost.py", "_load_store"): "trace of an app",
    ("apphost.py", "_store_set"): "error an app gets, and its trace",
    ("apphost.py", "_call"): "RPC protocol error an app gets",
    ("crashdecode.py", "decode_panic"): "stored with the crash record beside its `state`; reason_text() says it in the reader's language",
}
HUB_CONSTANTS = {"FAILED_WHY", "TOOL_EXIT", "NO_FRAMES", "BAD_CHIP"}         # formats of those stored reasons, which reason_text() recognizes


def hub_texts(name):
    """(function, string) of every string constant of hub/<name> that is not a docstring, an argument of an emit() call or a constant above."""
    out = []

    def walk(node, func):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "emit":
            return
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) in HUB_CONSTANTS:
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and func is None:
            func = node.name
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append((func, node.value))
        for child in ast.iter_child_nodes(node):
            walk(child, func)
    walk(ast.parse((ROOT / "hub" / name).read_text(encoding="utf-8")), None)
    return out


class SourceTests(unittest.TestCase):
    def test_no_chinese_text_is_written_into_the_hub_modules_a_person_hears(self):
        found, used = [], set()
        for name in HUB_FILES:
            for func, s in hub_texts(name):
                if CJK.search(s):
                    if (name, func) in HUB_SKIP:
                        used.add((name, func))
                    else:
                        found.append("hub/%s %s: %r" % (name, func, s[:60]))
        self.assertEqual(found, [], "%d texts to move to i18n/<lang>/hub.json" % len(found))
        self.assertEqual(set(HUB_SKIP) - used, set(), "entries that nothing needs any more")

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


class HubSentences(unittest.TestCase):
    """Sentences of hub/ modules that the command line passes on: in the language of the person who called it."""

    def both(self, *args, code=1):
        out = []
        for lang in ("en_US.UTF-8", "zh_TW.UTF-8"):
            r = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), *args], capture_output=True, text=True, cwd=ROOT, timeout=90, env=clean_env(LANG=lang))
            self.assertEqual(r.returncode, code, r.stdout + r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            self.assertNotIn("hub.", r.stderr.replace("hub.json", ""))
            out.append(r.stdout + r.stderr)
        return out

    def test_a_missing_or_open_secrets_file(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
            env = Path(tmp) / "x.env"
            en, zh = self.both("device", "build", "epd154g", "--env", str(env))
            self.assertNotRegex(en, CJK)
            self.assertIn("chmod 600", en)
            self.assertIn("找不到 secrets 檔", zh)
            env.write_text("A=1\n")
            env.chmod(0o644)
            en, zh = self.both("device", "build", "epd154g", "--env", str(env))
            self.assertNotRegex(en, CJK)
            self.assertIn("644", en)
            self.assertIn("的權限是 644", zh)

    def test_a_bad_app_toml(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
            d = Path(tmp) / "bad"
            d.mkdir()
            (d / "main.lua").write_text("")
            for toml, words in (('id = "bad"\nrequires_contract = -1\n', "要是 0 以上的整數"), ('id = "bad"\n[settings.s]\nkind = "toggle"\n', "的 default 要是 bool"),
                                ('id = "other"\n', "要和目錄名稱一樣"), ("id = \n", "讀不懂")):
                (d / "app.toml").write_text(toml)
                en, zh = self.both("app", "pack", str(d), "--to", str(Path(tmp) / "out"), code=2)
                self.assertNotRegex(en, CJK)
                self.assertIn(words, zh)

    def test_a_stored_app_error_follows_the_reader(self):
        from hub import msg
        from hub.apphost import AppError, load_app
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
            with self.assertRaises(AppError) as cm:
                load_app(tmp)
        stored = json.loads(json.dumps(msg.dump(msg.T("fault.start_failed", err=cm.exception))))
        self.assertNotRegex(msg.say(msg.load(stored), "en"), CJK)
        self.assertIn("app.toml 不存在", msg.say(msg.load(stored), "zh-TW"))

    def test_why_a_crash_was_not_decoded(self):
        from hub import crashdecode as D
        cases = [D.decode_panic("/nonexistent", ["task=a cause=1"]), D.decode_panic("/nonexistent", ["task=a cause=1 pc=0x40000001"]),
                 D.decode_panic("/nonexistent", ["task=a cause=1 pc=0x40000001 app=abcdef12"]), D.decode_idf_panic("/nonexistent", "ESP-ROM:esp32c3\nabort()"),
                 {"state": D.FAILED, "reason": D.NO_FRAMES}, {"state": D.FAILED, "reason": D.FAILED_WHY % (D.TOOL_EXIT % (3, "boom"))},
                 {"state": D.NO_TOOL}, {"state": D.MISMATCH, "app": "abcdef12"}]
        self.assertEqual([c["state"] for c in cases[:4]], [D.NO_ADDR, D.NO_APP, D.NO_ELF, D.FAILED])
        for c in cases:
            en, zh = D.reason_text(c, "en"), D.reason_text(c, "zh-TW")
            self.assertTrue(en and zh and "hub." not in en, c)
            self.assertNotRegex(en, CJK)
            self.assertRegex(zh, CJK)
        self.assertIn("boom", D.reason_text(cases[5], "en"))
        self.assertIsNone(D.reason_text({"state": D.OK, "reason": None}, "en"))


if __name__ == "__main__":
    unittest.main()
