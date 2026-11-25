"""Where the SDK is.

The platform depends on the SDK, pinned as the submodule `deps/edgeweave-sdk`: importing this module puts it on `sys.path`, so `import contract`, `link`,
`scene` and `runtime` work as before, and points EDGEWEAVE_BUILD at this repository's `build/` so that the SDK's Python modules and C artifacts agree on
where the artifacts are. Every entry point (bin/weave, the packages, the tools, the tests) imports it first.

The platform depends on nothing else: not on a board pack, not on a device product. It finds boards through the `boards` setting (plugins/sources.py).
`tests/test_platform_independence.py` keeps it that way.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SDK_ROOT = Path(os.environ.get("EDGEWEAVE_SDK") or ROOT / "deps" / "edgeweave-sdk")

if not (SDK_ROOT / "contract" / "capabilities.toml").is_file():
    raise ImportError("the SDK is missing: %s (run `git submodule update --init --recursive`, or set EDGEWEAVE_SDK)" % SDK_ROOT)
# The SDK goes after everything that is already on sys.path, never in front of the platform: the SDK repository is a library root here (contract, link, scene,
# runtime), but it also has a `tests` package of its own, the same name as the platform's. Plugins and app repositories write `from tests.support_env import ...`
# and mean the platform's; whichever came first on sys.path would win, so the SDK must not be first, whatever the entry point (python -m puts the working
# directory in front of PYTHONPATH). Nothing in the SDK needs to shadow a platform module: the one other name both have, `link`, is a package in the SDK and a
# namespace folder here, and a package always wins over a namespace folder.
if str(SDK_ROOT) not in sys.path:
    sys.path.append(str(SDK_ROOT))
os.environ.setdefault("EDGEWEAVE_BUILD", str(ROOT / "build"))
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
