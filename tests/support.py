"""測試共用：需要的 C 產物不存在就呼叫 make 建。"""
import os
import subprocess
from pathlib import Path
from tests.paths import TEST_BOARDS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def build(target):
    p = ROOT / target
    r = subprocess.run(["make", "-s", target], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("make %s 失敗：\n%s%s" % (target, r.stdout, r.stderr))
    return p


def with_vibe_agent(tmp, env=None):
    """An environment in which the command of the vibe mode is there: `weave ui` and `weave doctor` look for it on PATH, and a contributor's computer need not have it."""
    env = dict(os.environ if env is None else env)
    d = Path(tmp) / "agent-bin"
    d.mkdir(exist_ok=True)
    (d / "claude").write_text("#!/bin/sh\nexit 1\n")
    (d / "claude").chmod(0o755)
    return {**env, "PATH": "%s:%s" % (d, env.get("PATH", ""))}


def sandbox_env(home, base=None, **extra):
    """A minimal environment for running bin/weave with HOME sandboxed to a scratch dir.

    Sandboxing HOME also hides the user site-packages, where the README installs
    pillow on systems whose python has no system pillow (Ubuntu + deadsnakes), so
    carry the directory that provides PIL in this process: the sandboxed command
    sees exactly the dependency the project declares, however it was installed
    (system package, --user, virtualenv). When PIL is not importable here, nothing
    is added and the command fails the same way it would outside the sandbox.
    """
    env = dict(base) if base is not None else {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
                                               "EDGEWEAVE_LANG": "zh-TW"}
    env["HOME"] = str(home)
    try:
        import PIL
        provider = os.path.dirname(os.path.dirname(os.path.abspath(PIL.__file__)))
        env["PYTHONPATH"] = provider + os.pathsep + env["PYTHONPATH"] if "PYTHONPATH" in env else provider
    except ImportError:
        pass
    env.update(extra)
    return env


_GHOST_BOARD = {}


def e1002_ghost_board(ghost_hard=200, ghost_low=100, partial_clean=False, **extra):
    """E1002 的板子描述，但 ghost_hard、ghost_low、partial_clean 改成指定的值（回傳暫存的 toml 路徑，給 FakeDevice 用；結束時自己清掉）。

    boards/seeed-reterminal-e1002.toml 現在是 ghost_hard＝1、ghost_low＝1、partial_clean＝true（局部和整頁交替，2026-11-23），
    但殘影債的機制（node_refresh、假裝置、Hub 夜間洗白）要用比較高的門檻、而且不洗白（partial_clean＝false）才測得到各條規則：
    這些測試用這份改過的副本。C 節點對應的是 --ghost-hard、--ghost-low 與 --partial-clean。
    extra：再加進 display.scene.spec 的欄位（partial_area_pct、clean_fast；整數或布林），C 節點對應 --partial-area-pct 等。
    """
    key = (ghost_hard, ghost_low, bool(partial_clean), tuple(sorted(extra.items())))
    if key not in _GHOST_BOARD:
        import atexit
        import re
        import shutil
        import tempfile
        src = (TEST_BOARDS / "seeed-reterminal-e1002.toml").read_text(encoding="utf-8")
        text = src
        for name, value in (("ghost_hard", ghost_hard), ("ghost_low", ghost_low)):
            text, n = re.subn(r"(?m)^(\s*%s\s*=\s*)\d+" % name, lambda m: m.group(1) + str(value), text)
            if n != 1:
                raise RuntimeError("seeed-reterminal-e1002.toml 裡找不到唯一的 %s" % name)
        text, n = re.subn(r"(?m)^(\s*partial_clean\s*=\s*)(?:true|false)", lambda m: m.group(1) + ("true" if partial_clean else "false"), text)
        if n != 1:
            raise RuntimeError("seeed-reterminal-e1002.toml 裡找不到唯一的 partial_clean")
        if extra:
            add = "".join("\n%s = %s" % (k, str(v).lower() if isinstance(v, bool) else int(v)) for k, v in sorted(extra.items()))
            text, n = re.subn(r"(?m)^(\s*partial_clean\s*=\s*(?:true|false)[^\n]*)", lambda m: m.group(1) + add, text)
            if n != 1:
                raise RuntimeError("seeed-reterminal-e1002.toml 裡找不到唯一的 partial_clean")
        d = tempfile.mkdtemp(prefix="edgeweave-board-", dir="/var/tmp")
        atexit.register(shutil.rmtree, d, True)
        p = Path(d) / ("seeed-reterminal-e1002-ghost%d-%d-clean%d-%d.toml" % (ghost_hard, ghost_low, int(bool(partial_clean)), len(_GHOST_BOARD)))
        p.write_text(text, encoding="utf-8")
        _GHOST_BOARD[key] = p
    return _GHOST_BOARD[key]


_LEGACY_BOARD = {}


def e1002_legacy_board():
    """已出貨的舊 E1002 韌體（v0.1.3）的宣告：只有已淘汰的 partial_max＝1（和 partial_clean），沒有 ghost_hard、ghost_low（回傳暫存的 toml 路徑）。
    假裝置只認新欄位，所以這份只用來測 Hub 怎麼看宣告（夜間洗白），不拿來測刷新行為。"""
    if "p" not in _LEGACY_BOARD:
        import atexit
        import re
        import shutil
        import tempfile
        text = (TEST_BOARDS / "seeed-reterminal-e1002.toml").read_text(encoding="utf-8")
        text, n = re.subn(r"(?m)^(\s*)ghost_hard\s*=\s*\d+[^\n]*", lambda m: m.group(1) + "partial_max = 1", text)
        text, m = re.subn(r"(?m)^\s*ghost_low\s*=\s*\d+[^\n]*\n", "", text)
        if n != 1 or m != 1:
            raise RuntimeError("seeed-reterminal-e1002.toml 裡找不到唯一的 ghost_hard／ghost_low")
        d = tempfile.mkdtemp(prefix="edgeweave-board-", dir="/var/tmp")
        atexit.register(shutil.rmtree, d, True)
        p = Path(d) / "seeed-reterminal-e1002-legacy.toml"
        p.write_text(text, encoding="utf-8")
        _LEGACY_BOARD["p"] = p
    return _LEGACY_BOARD["p"]
