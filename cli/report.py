"""指令的輸出：預設只印簡短摘要，完整內容寫到 out/logs/，--json 給 agent。"""
import json
import sys
import time
from pathlib import Path

from cli.lang import T

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "out" / "logs"


class Report:
    def __init__(self, command, as_json=False):
        self.command, self.as_json = command, as_json
        self.summary = []
        self.details = []
        self.data = {}
        self.ok = True
        stamp = time.strftime("%Y%m%d-%H%M%S")
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.log_path = LOG_DIR / ("%s-%s-%d.log" % (command.replace(" ", "-"), stamp, int(time.time() * 1000) % 1000))

    def say(self, line):
        """摘要（會印在螢幕上，也會進 log）。"""
        self.summary.append(line)

    def detail(self, line):
        """只進 log。"""
        self.details.append(line)

    def fail(self, line):
        self.ok = False
        self.summary.append(line)

    def finish(self, extra=None):
        data = dict(self.data)
        data.update(extra or {})
        data["ok"] = self.ok
        rel = _rel(self.log_path)
        data["log"] = rel
        self.log_path.write_text("\n".join(self.summary + [""] + self.details) + "\n", encoding="utf-8")
        if self.as_json:
            print(json.dumps(data, ensure_ascii=False, indent=2, default=_jsonable))
        else:
            for line in self.summary:
                print(line)
            print(T("cli.full_output") + rel)
        return 0 if self.ok else 1


def _rel(p):
    try:
        return str(Path(p).resolve().relative_to(ROOT))
    except ValueError:
        return str(p)


def _jsonable(o):
    if isinstance(o, bytes):
        return {"bytes": len(o)}
    if isinstance(o, Path):
        return str(o)
    return str(o)


def die(msg, as_json=False, code=2):
    if as_json:
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    else:
        print(T("cli.error_prefix") + msg, file=sys.stderr)
    return code
