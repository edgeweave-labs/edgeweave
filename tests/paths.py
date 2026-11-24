"""Paths the platform's tests share. The tests use no repository but this one and the SDK: the real boards they need come as fixtures (tests/fixtures/boards/)."""
import hashlib
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_BOARDS = ROOT / "tests" / "fixtures" / "boards"       # copies of real board profiles (the board packs own the originals)
FIXTURE_NODE_LIMITS = ROOT / "tests" / "fixtures" / "node_limits_e1002.h"


def _stage_boards():
    """The platform's own boards/ (simulated nodes, the host's services) and the fixtures as one folder of <id>.toml files (symlinks): code that expects
    "the boards folder" keeps working. One folder per content, shared by every process of a test run."""
    srcs = [ROOT / "boards", FIXTURE_BOARDS]
    names = sorted((d.name + "/" + f.name + "@%d" % f.stat().st_mtime_ns) for d in srcs if d.is_dir() for f in d.glob("*.toml"))
    key = hashlib.sha1("|".join([str(ROOT)] + names).encode()).hexdigest()[:12]
    dst = Path("/var/tmp") / ("edgeweave-testboards-%d-%s" % (os.getuid(), key))
    if dst.is_dir():
        return dst
    tmp = Path(tempfile.mkdtemp(prefix="boards.", dir="/var/tmp"))
    seen = set()
    for d in srcs:
        for f in sorted(d.glob("*.toml")) if d.is_dir() else []:
            if f.name not in seen:
                seen.add(f.name)
                (tmp / f.name).symlink_to(f)
    try:
        tmp.rename(dst)
    except OSError:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    return dst


TEST_BOARDS = _stage_boards()
