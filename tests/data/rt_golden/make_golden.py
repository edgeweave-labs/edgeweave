"""錄對照輸出：用「拆分前」的 build/weave-rt 把每個情境的 stdout 存成 *.out。

只在行為「刻意」改變時才重錄（用法：make build/weave-rt && /usr/bin/python3 tests/data/rt_golden/make_golden.py）。
拆分 weave_rt 那次是用拆分前的 runtime/weave_rt.c（git d83638e）編出來的 binary 錄的。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

import scenarios  # noqa: E402

for name in scenarios.NAMES:
    out = scenarios.run(name, ROOT / "build" / "weave-rt")
    (Path(__file__).parent / (name + ".out")).write_bytes(out)
    print(name, len(out.splitlines()), "行")
