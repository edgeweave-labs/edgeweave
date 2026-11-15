"""out/hub.json：前景執行的 Hub 把連線資訊寫在這裡，其他指令（pool、press、shot…）讀它。
只聽 127.0.0.1；token 隨機產生，檔案權限 0600。"""
import json
import os
from pathlib import Path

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


def read(path=DEFAULT):
    p = Path(path)
    if not p.exists():
        raise NoHub("沒有在跑的 Hub（找不到 %s）。先在另一個終端機執行 `bin/weave hub`，或對 pool 加 --demo。" % p)
    info = json.loads(p.read_text())
    try:
        os.kill(info["pid"], 0)
    except (ProcessLookupError, PermissionError):
        raise NoHub("%s 是舊的（行程 %s 已經不在）。重新執行 `bin/weave hub`。" % (p, info.get("pid"))) from None
    return info


async def tool_client(info, name=None):
    """以「工具節點」身分連上 Hub（沒有能力、不進能力池），並訂閱目錄。"""
    c = Client(name or "cli-%d" % os.getpid(), "cli", [], info["token"])
    await c.connect(info["host"], info["port"])
    await c.watch_directory()
    return c
