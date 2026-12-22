"""The platform does not depend on anything downstream.

Dependency runs one way: board packs and device products -> SDK <- platform. The platform's code, build files and tests name no board pack, no device product and no
folder next to this repository; what they need of a real board comes as a fixture (tests/fixtures/) or from the simulated boards of boards/.
(Documents may talk about the repositories: they are not code.)
"""
import ast
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
THIS = Path(__file__).resolve().relative_to(ROOT).as_posix()
CODE = {".py", ".toml", ".mk", ".sh", ".json", ".yml", ".yaml", ".cfg", ".txt", ".cmake", ".c", ".h", ".lua", ".env", ""}
TESTS_ONLY = ("tests/", "sim/")                  # folders no program uses
FORBIDDEN = [
    (re.compile(r"edgeweave-(board-[a-z0-9]+|metalio(?!-\d))"), "names a board pack or the device product"),
    (re.compile(r"\.\./edgeweave\b"), "a path next to this repository"),
    (re.compile(r"\bDEV_(IDF|PRODUCT|SYSAPPS|FIRMWARE|EW_SYSTEM|TESTS_C|DOCS|BOARDS|REPOS)\b|EDGEWEAVE_DEV_REPOS|devlayout"), "the development layout of the downstream repositories"),
    (re.compile(r"ROOT\.parent\b|parents\[2\]|\"\.\.\"\s*/\s*\"edgeweave"), "walks out of this repository"),
]


def tracked():
    r = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True, text=True)          # tracked and new files
    files = [f for f in r.stdout.split("\0") if f] if r.returncode == 0 else [str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if p.is_file()]
    for rel in files:
        p = ROOT / rel
        if rel == THIS or rel.startswith(("deps/", "build/", "out/", "docs/", ".agents/")) or rel.endswith(".md") or not p.is_file() or p.is_symlink():
            continue
        if p.suffix.lower() in CODE or p.name in ("Makefile", "bin/weave", "weave"):
            yield rel, p


class Independence(unittest.TestCase):
    def test_no_code_or_test_refers_to_a_downstream_repository(self):
        bad = []
        for rel, p in tracked():
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                for rx, why in FORBIDDEN:
                    if rx.search(line):
                        bad.append("%s:%d: %s: %s" % (rel, n, why, line.strip()[:110]))
        self.assertEqual(bad, [], "\n".join(bad[:30]))

    def test_what_ships_does_not_use_what_is_only_for_the_tests(self):
        """The stand-in device and the rest of the tests' own code can change with a test, and a program that uses them would break with it."""
        bad = []
        for rel, p in tracked():
            if p.suffix == ".py" and not rel.startswith(TESTS_ONLY):
                for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                    names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
                    bad += ["%s:%d: import of %s" % (rel, node.lineno, n) for n in names if (n + "/").replace(".", "/").startswith(TESTS_ONLY)]
        self.assertEqual(bad, [], "\n".join(bad))

    def test_the_check_sees_the_files_that_matter(self):
        names = {rel for rel, _ in tracked()}
        for want in ("Makefile", "sdk_path.py", "cli/device.py", "tests/__init__.py", "tests/paths.py"):
            self.assertIn(want, names)

    def test_the_rules_catch_what_they_should(self):
        for line in ("x = '../edgeweave-board-e1002/idf'", "ROOT.parent / 'edgeweave-metalio'", "from tests.devlayout import DEV_IDF", "DOWNSTREAM = ../edgeweave-x"):
            self.assertTrue(any(rx.search(line) for rx, _ in FORBIDDEN), line)

    def test_the_platform_has_no_firmware_or_board_layer_of_its_own(self):
        for rel in ("firmware", "contract", "runtime", "scene", "sysapps", "idf"):
            self.assertFalse((ROOT / rel).exists(), rel)


if __name__ == "__main__":
    unittest.main()
