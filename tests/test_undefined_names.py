"""Every name a Python file uses exists: it is bound in the file or it is a builtin.

Python looks a name up when the line runs. A name whose import went away with a refactoring therefore stays silent until somebody takes that branch, and in an error path
that is the moment the reason is needed. `symtable` is the compiler's own answer to which names a scope takes from the module, so nothing is guessed here.
Not seen: a name that is bound on one path only, a name taken from an object (`module.name`), and a file with `from x import *` (it says so instead).
"""
import builtins
import subprocess
import symtable
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIVEN = set(dir(builtins)) | {"__file__", "__path__", "__annotations__", "__conditional_annotations__"}          # what a module has without binding it


def scopes(table):
    yield table
    for child in table.get_children():
        yield from scopes(child)


def undefined_names(text, name):
    """{name: the scopes that use it} of the names that nothing binds."""
    top = symtable.symtable(text, name, "exec")
    every = list(scopes(top))
    bound = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    bound |= {s.get_name() for t in every[1:] for s in t.get_symbols() if s.is_declared_global() and (s.is_assigned() or s.is_imported())}
    out = {}
    for t in every:
        for s in t.get_symbols():
            if s.is_referenced() and (s.is_global() or t is top) and s.get_name() not in bound | GIVEN:
                out.setdefault(s.get_name(), []).append(t.get_name())
    return out


class UndefinedNames(unittest.TestCase):
    def test_every_name_in_the_repository_is_bound(self):
        files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
        files = [f for f in files if f and (ROOT / f).is_file()]
        self.assertGreater(len(files), 100, "the list of files is not the repository's")
        bad = []
        for f in files:
            text = (ROOT / f).read_text(encoding="utf-8")
            bad += ["%s: %s (in %s)" % (f, n, ", ".join(sorted(set(where)))) for n, where in sorted(undefined_names(text, f).items())]
        self.assertEqual(bad, [], "names that nothing binds:\n" + "\n".join(bad))

    def test_the_check_sees_the_name_and_leaves_the_rest(self):
        text = '''import os
def fail(e):
    if isinstance(e, socket.gaierror):
        return os.name
def sets():
    global later
    later = 1
class A:
    x = 1
    y = x
    def f(self, *a, **k):
        return [later + i for i in a], __class__, __file__, len(k), (lambda q: q + z)(1)
try:
    import json
except ImportError:
    json = None
print(json, A)
'''
        self.assertEqual(undefined_names(text, "t.py"), {"socket": ["fail"], "z": ["lambda"]})


if __name__ == "__main__":
    unittest.main()
