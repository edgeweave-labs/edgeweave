"""weave app test <app>: run the unittest suite in the app's own repository (its tests/ folder).

The suite is loaded as the package `app_tests` (a mirror of the app's tests/ in a temporary folder), so the app's tests never clash with
the platform's own `tests` package: `from tests.support import build` is the platform's test support, relative imports
(`from .support import X`) are the app's own. The platform sets the environment:
  PYTHONPATH          the platform repository, the folder with `app_tests`, the SDK (`import contract` works as the first line of a test, before any platform package
                      has put the SDK on sys.path; it comes after the platform so the SDK's own `tests` package cannot shadow the platform's), and the python_path of every loaded plugin
  EDGEWEAVE_ROOT      the platform repository
  EDGEWEAVE_APP_DIR   the app's folder (its repository root); the tests run with it as the working directory
  EDGEWEAVE_PLUGINS   the plugins in effect (the platform's `tests` package would otherwise reset the list to none)
  EDGEWEAVE_WORKSPACE the workspace in effect
Everything after the app name goes to unittest (for example `-k name -v`)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import plugins
from cli.lang import T
from plugins import sources
from sdk_path import SDK_ROOT

ROOT = Path(__file__).resolve().parent.parent
TAIL = 60
PACKAGE = "app_tests"


def find(name):
    """The app folder for a name (workspace first, then examples) or an explicit folder path; None when there is none."""
    p = Path(name).expanduser()
    if (os.sep in name or name.startswith(".")) and (p / "app.toml").is_file():
        return p.resolve()
    _, d = sources.find_app(name)
    return d


def mirror(tests_dir, into):
    """A package `app_tests` in `into` whose entries are links to the entries of the app's tests/ (plus an __init__.py when the app has none)."""
    pkg = Path(into) / PACKAGE
    pkg.mkdir()
    for entry in Path(tests_dir).iterdir():
        if entry.name != "__pycache__":
            (pkg / entry.name).symlink_to(entry.resolve())
    if not (pkg / "__init__.py").exists():
        (pkg / "__init__.py").write_text("", encoding="utf-8")
    return pkg


def env_for(app_dir, mount, base=None):
    env = dict(base if base is not None else os.environ)
    paths = [str(ROOT), str(mount), str(SDK_ROOT)]
    loaded = plugins.discover().loaded
    for p in loaded:
        paths += [str(x) for x in p.python_path]
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["EDGEWEAVE_ROOT"] = str(ROOT)
    env["EDGEWEAVE_APP_DIR"] = str(app_dir)
    env["EDGEWEAVE_PLUGINS"] = os.pathsep.join(str(p.root) for p in loaded)
    env["EDGEWEAVE_WORKSPACE"] = str(plugins.workspace_dir())
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run(a, die, Report):
    d = find(a.app)
    if d is None:
        return die(T("cli.apptest.not_found", app=a.app), a.json, 2)
    if not (d / "tests").is_dir():
        return die(T("cli.apptest.no_tests", name=d.name), a.json, 2)
    extra = [x for x in a.unittest_args if x != "--"]
    with tempfile.TemporaryDirectory(prefix="weave-app-test-", dir="/var/tmp") as mount:
        pkg = mirror(d / "tests", mount)
        argv = [sys.executable, "-W", "ignore::ResourceWarning", "-m", "unittest", "discover", "-s", str(pkg), "-t", mount] + extra
        r = subprocess.run(argv, cwd=str(d), env=env_for(d, mount), capture_output=True, text=True)
    out = (r.stdout + r.stderr).rstrip().splitlines()
    rep = Report("app-test", a.json)
    for line in out[-TAIL:]:
        rep.say(line)
    rep.ok = r.returncode == 0
    rep.data.update(app=d.name, dir=str(d), returncode=r.returncode, tail=out[-TAIL:])
    return rep.finish()
