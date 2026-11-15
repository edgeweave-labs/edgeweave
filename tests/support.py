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
