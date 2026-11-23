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


def e1002_partial_board(partial_max=4):
    """E1002 的板子描述，但 partial_max 改成 partial_max（回傳暫存的 toml 路徑，給 SimNode 用；結束時自己清掉）。

    boards/seeed-reterminal-e1002.toml 的 partial_max 是 0（2026-11-23 owner 真機目視：局部刷新漸層偏藍，先關掉、程式碼保留），
    但局部刷新的機制（node_refresh、模擬節點、Hub 夜間洗白）仍要有測試守住：這些測試用這份改過的副本。C 節點對應的是 --partial-max。
    """
    if partial_max not in _PARTIAL_BOARD:
        import atexit
        import re
        import shutil
        import tempfile
        src = (ROOT / "boards" / "seeed-reterminal-e1002.toml").read_text(encoding="utf-8")
        text, n = re.subn(r"(?m)^(\s*partial_max\s*=\s*)\d+", lambda m: m.group(1) + str(partial_max), src)
        if n != 1:
            raise RuntimeError("seeed-reterminal-e1002.toml 裡找不到唯一的 partial_max")
        d = tempfile.mkdtemp(prefix="edgeweave-board-", dir="/var/tmp")
        atexit.register(shutil.rmtree, d, True)
        p = Path(d) / ("seeed-reterminal-e1002-partial%d.toml" % partial_max)
        p.write_text(text, encoding="utf-8")
        _PARTIAL_BOARD[partial_max] = p
    return _PARTIAL_BOARD[partial_max]
