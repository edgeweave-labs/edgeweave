"""The words: the workbench and the catalogs follow docs/reference/glossary.md.
- every key the browser code asks for exists in both languages;
- every key the Python code asks for through i18n exists;
- the retired words (docs/reference/glossary.md, "Retired words") do not appear in the catalogs, the workbench's page code or the workbench's Python strings."""
import ast
import json
import re
import unittest
from pathlib import Path

import i18n
from tests.support import ROOT

STATIC = ROOT / "workbench" / "static"
RETIRED_ZH = ["正式場", "模擬場", "小專案", "節點", "真機", "未登記", "服務能力", "等它醒來換上", "目前場地"]      # also 上一版 unless it is 退回上一版 (RETIRED_ZH_RE)
RETIRED_ZH_RE = r"(?<!退回)上一版"
RETIRED_EN = [r"production field", r"mini[- ]?project", r"real device", r"go live", r"unregistered", r"\bnodes?\b"]
DYNAMIC = ("app.state.", "dstate.", "perm.", "vibe.status.", "vibe.node.", "color.", "ctrl.sensor.", "need.count.", "venue.", "kind.", "dev.err.",
           "board.status.", "board.origin.", "board.conf.", "sensor.", "tl.", "rule.", "elem.", "who.", "srv.", "dev.", "board.", "usb.decode.", "cli.")


def js_code(name):
    """A page script without its comments (strings stay)."""
    s = (STATIC / name).read_text(encoding="utf-8")
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return re.sub(r"(^|\s)//.*$", r"\1", s, flags=re.M)


def py_strings(path):
    """String constants of a Python file, docstrings left out."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    doc = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                doc.add(id(first.value))
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc]


class KeysExistTests(unittest.TestCase):
    def test_browser_keys_exist_in_every_language(self):
        used = set()
        for js in STATIC.glob("*.js"):
            for m in re.finditer(r"""\bT\(\s*['"]([\w.]+)['"]""", js_code(js.name)):
                used.add(m.group(1))
        self.assertGreater(len(used), 200)
        for lang in i18n.LANGS:
            cat = i18n.catalog(lang)
            missing = sorted(k for k in used if k not in cat and not k.endswith("."))
            self.assertEqual(missing, [], "missing in %s" % lang)

    def test_server_keys_exist_in_every_language(self):
        used = set()
        for p in list((ROOT / "workbench").glob("*.py")) + [ROOT / "hub" / "devices.py"]:
            for s in py_strings(p):
                if re.fullmatch(r"(srv|tl|who|kind|rule|elem|sensor|dev\.err|dev)\.[\w.]+", s):
                    used.add(s)
        self.assertGreater(len(used), 50)
        for lang in i18n.LANGS:
            cat = i18n.catalog(lang)
            self.assertEqual(sorted(k for k in used if k not in cat and not k.endswith(".")), [], lang)


class RetiredWordsTests(unittest.TestCase):
    def test_catalogs_do_not_use_the_retired_words(self):
        for p in (ROOT / "i18n" / "zh-TW").glob("*.json"):
            text = p.read_text(encoding="utf-8")
            for w in RETIRED_ZH + ["上線"]:
                if p.name in ("cli.json",) and w in ("節點",):         # the CLI may still talk about the protocol's node in places the CLI fork listed
                    continue
                self.assertFalse(w in text, "%s: %s" % (p.name, w))
            self.assertIsNone(re.search(RETIRED_ZH_RE, text), "%s: 上一版" % p.name)
        for p in (ROOT / "i18n" / "en").glob("*.json"):
            text = re.sub(r"\{\w+\}", "", "\n".join(json.loads(p.read_text(encoding="utf-8")).values()).lower())          # the words only: not the keys, not the {placeholders}
            text = re.sub(r"--nodes?\b|\bnodes?[./]\S*", "", text)          # identifiers: --node, node.sleep.hold, nodes/ are code, not words
            for pat in RETIRED_EN:
                found = re.search(pat, text)
                self.assertIsNone(found, "%s: %s" % (p.name, found and found.group(0)))

    def test_page_code_does_not_use_the_retired_words(self):
        for js in list(STATIC.glob("*.js")) + [STATIC / "index.html"]:
            code = js_code(js.name) if js.suffix == ".js" else js.read_text(encoding="utf-8")
            for w in RETIRED_ZH + ["上線"]:
                self.assertFalse(w in code, "%s: %s" % (js.name, w))
            found = re.search(r".{0,30}[\u4e00-\u9fff].{0,10}", code.replace("繁體中文", ""))
            self.assertIsNone(found, "%s still has Chinese text outside the catalogs: %s" % (js.name, found and found.group(0)))

    def test_workbench_python_does_not_use_the_retired_words(self):
        for p in (ROOT / "workbench").glob("*.py"):
            for s in py_strings(p):
                for w in RETIRED_ZH + ["上線"]:
                    self.assertFalse(w in s, "%s: %r" % (p.name, s[:80]))


if __name__ == "__main__":
    unittest.main()
