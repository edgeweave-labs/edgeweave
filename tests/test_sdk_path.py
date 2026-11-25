"""The SDK and the platform each have a top-level `tests` package. Putting the SDK on sys.path (sdk_path.py) must never let the SDK's `tests` shadow the platform's:
plugins and app repositories write `from tests.support_env import TOKEN` and mean the platform's. Both tests fail while sdk_path puts the SDK in front of the platform."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sdk_path import SDK_ROOT
from tests.paths import ROOT

PY = "/usr/bin/python3"
WEAVE = [PY, str(ROOT / "bin" / "weave")]


def fake_sdk(into):
    """A copy of the SDK in use with a `tests` package of its own, as the real SDK has one (whatever the pinned version does about it)."""
    sdk = Path(into) / "sdk"
    sdk.mkdir()
    for name in ("contract", "link", "scene", "runtime"):
        (sdk / name).symlink_to(SDK_ROOT / name)
    (sdk / "tests").mkdir()
    (sdk / "tests" / "__init__.py").write_text("SDK_TESTS = True\n", encoding="utf-8")
    return sdk


class SdkDoesNotShadowThePlatform(unittest.TestCase):
    def test_platform_tests_package_wins_whatever_is_imported_first(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            sdk = fake_sdk(d)
            code = ("import sdk_path, tests; from pathlib import Path\n"
                    "assert Path(tests.__file__).resolve() == Path(%r).resolve(), tests.__file__\n"
                    "assert not hasattr(tests, 'SDK_TESTS')\n" % str(ROOT / "tests" / "__init__.py"))
            env = {**os.environ, "EDGEWEAVE_SDK": str(sdk), "PYTHONPATH": str(ROOT), "EDGEWEAVE_BUILD": str(Path(d) / "build")}
            r = subprocess.run([PY, "-c", code], cwd=d, env=env, capture_output=True, text=True)   # cwd elsewhere: sys.path[0] is not the platform
            self.assertEqual(r.returncode, 0, r.stderr)

    def app_test(self, source):
        """`weave app test` of a new app whose tests/test_it.py is `source`."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            env = {**os.environ, "EDGEWEAVE_WORKSPACE": str(Path(d) / "ws")}
            r = subprocess.run(WEAVE + ["app", "new", "hello"], env=env, capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            t = Path(d) / "ws" / "hello" / "tests"
            t.mkdir()
            (t / "test_it.py").write_text(source, encoding="utf-8")
            return subprocess.run(WEAVE + ["app", "test", "hello"], env=env, capture_output=True, text=True, cwd=ROOT)

    def test_app_test_imports_the_platform_support_after_the_platform_packages(self):
        """The failure seen in the field: an app's test support imports a platform package (which puts the SDK on sys.path) and only then `tests.support_env`."""
        r = self.app_test(
            "import unittest\n\nfrom hub.hub import Hub  # noqa: F401  (a platform package first: it puts the SDK on sys.path)\n"
            "from tests.support_env import TOKEN\n\n\nclass T(unittest.TestCase):\n    def test_token(self):\n        self.assertTrue(TOKEN)\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_app_test_can_import_the_sdk_as_its_first_line(self):
        """The other failure of the same run: `import contract` before any platform package had put the SDK on sys.path."""
        r = self.app_test(
            "import contract\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_contract(self):\n        self.assertTrue(contract.__file__)\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
