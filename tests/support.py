"""測試共用：需要的 C 產物不存在就呼叫 make 建。"""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build(target):
    p = ROOT / target
    r = subprocess.run(["make", "-s", target], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("make %s 失敗：\n%s%s" % (target, r.stdout, r.stderr))
    return p


_PARTIAL_BOARD = {}


def e1002_partial_board(partial_max=4, partial_clean=False, **extra):
    """E1002 的板子描述，但 partial_max、partial_clean 改成指定的值（回傳暫存的 toml 路徑，給 SimNode 用；結束時自己清掉）。

    boards/seeed-reterminal-e1002.toml 現在是 partial_max＝1、partial_clean＝true（局部和整頁交替，2026-11-23 owner），
    但局部刷新的機制（node_refresh、模擬節點、Hub 夜間洗白）要用比較長的連續局部（例如 4）、而且不洗白（partial_clean＝false）才測得到各條規則：
    這些測試用這份改過的副本。C 節點對應的是 --partial-max 與 --partial-clean。
    extra：再加進 display.scene.spec 的欄位（partial_area_pct、partial_budget_pct、full_after_s、clean_fast；整數或布林），C 節點對應 --partial-area-pct 等。
    """
    key = (partial_max, bool(partial_clean), tuple(sorted(extra.items())))
    if key not in _PARTIAL_BOARD:
        import atexit
        import re
        import shutil
        import tempfile
        src = (ROOT / "boards" / "seeed-reterminal-e1002.toml").read_text(encoding="utf-8")
        text, n = re.subn(r"(?m)^(\s*partial_max\s*=\s*)\d+", lambda m: m.group(1) + str(partial_max), src)
        if n != 1:
            raise RuntimeError("seeed-reterminal-e1002.toml 裡找不到唯一的 partial_max")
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
        p = Path(d) / ("seeed-reterminal-e1002-partial%d-clean%d-%d.toml" % (partial_max, int(bool(partial_clean)), len(_PARTIAL_BOARD)))
        p.write_text(text, encoding="utf-8")
        _PARTIAL_BOARD[key] = p
    return _PARTIAL_BOARD[key]
