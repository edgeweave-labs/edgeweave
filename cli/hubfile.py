"""out/hub.json：前景執行的 Hub 把連線資訊寫在這裡，其他指令（pool、press、shot…）讀它。
只聽 127.0.0.1；token 隨機產生，檔案權限 0600。"""
import json
import os
from pathlib import Path

from cli.lang import T
from hub.client import Client

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = Path(os.environ["WEAVE_HUB_FILE"]) if os.environ.get("WEAVE_HUB_FILE") else ROOT / "out" / "hub.json"


class NoHub(Exception):
    pass


def write(info, path=DEFAULT):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(info, f)


def remove(path=DEFAULT):
    try:
        Path(path).unlink()
    except FileNotFoundError:
        pass


def read_raw(path=DEFAULT):
    """Parse the file without the pid-alive check (None when missing or unparsable).

    Ownership decisions need the raw claim: a production Hub that is momentarily down still owns
    its file, and a workbench's own Hub must never overwrite or delete it."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def is_production(info):
    return bool(info) and info.get("mode") == "production"


def alive(info):
    if not info or not isinstance(info.get("pid"), int):
        return False
    try:
        os.kill(info["pid"], 0)
        return True
    except PermissionError:
        return True                      # exists, just not ours to signal
    except OSError:
        return False


def remove_if(path, pid, port):
    """Unlink only when the file still describes exactly this (pid, port).

    A Hub restarting or a workbench exiting must not delete a file another owner
    has since written (the production hubfile above all)."""
    info = read_raw(path)
    if info is not None and info.get("pid") == pid and info.get("port") == port and port is not None:
        remove(path)
        return True
    return False


def read(path=DEFAULT):
    p = Path(path)
    if not p.exists():
        raise NoHub(T("cli.hubfile.no_hub", path=p))
    info = json.loads(p.read_text())
    try:
        os.kill(info["pid"], 0)
    except (ProcessLookupError, PermissionError):
        raise NoHub(T("cli.hubfile.stale", path=p, pid=info.get("pid"))) from None
    return info


async def tool_client(info, name=None):
    """以「工具節點」身分連上 Hub（沒有能力、不進能力池），並訂閱目錄。"""
    c = Client(name or "cli-%d" % os.getpid(), "cli", [], info["token"])
    await c.connect(info["host"], info["port"])
    await c.watch_directory()
    return c
