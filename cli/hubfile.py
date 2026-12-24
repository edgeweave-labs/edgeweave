"""out/hub.json：前景執行的 Hub 把連線資訊寫在這裡，其他指令（pool、press、shot…）讀它。
只聽 127.0.0.1；token 隨機產生，檔案權限 0600。"""
import asyncio
import json
import os
import socket
from pathlib import Path

from cli.lang import T
from hub.client import Client
from link import wire

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = Path(os.environ["WEAVE_HUB_FILE"]) if os.environ.get("WEAVE_HUB_FILE") else ROOT / "out" / "hub.json"


class NoHub(Exception):
    pass


class HubPath(str):
    """A resolved Hub file that remembers whether the user named it.

    resolve() returns this (a plain string everywhere else): read() looks at
    .named to say "only this file is ever used" when the user pointed at it
    with --hub-file or WEAVE_HUB_FILE. Anything that wraps the value in
    Path()/str() keeps the path but drops the flag, which is the same as
    "not named".
    """
    def __new__(cls, path, named=False):
        self = super().__new__(cls, str(path))
        self.named = named
        return self


def named(a):
    """The file the user named (--hub-file flag or WEAVE_HUB_FILE), or None.

    Whether a file was named and which file it is are two different facts:
    the flag and the variable count as naming even when they point at the
    default location, and a named file is never replaced by another one.
    """
    flag = getattr(a, "hub_file", None)
    if flag:
        return Path(flag)
    env = os.environ.get("WEAVE_HUB_FILE")
    if env:
        return Path(env)
    return None


def _live_hub_file(a):
    from hub.deploystate import default_state_dir
    arg = getattr(a, "state_dir", None)
    if arg:
        return Path(arg).expanduser() / "hub.json"
    return default_state_dir() / "hub.json"


def ui_beside(path):
    """The workbench's own Hub file next to a Live Hub's file, if it runs one.

    A workbench without a Live Hub starts its own and writes it beside the
    Live file (hub.json.ui, cli/hubowner.py) instead of taking the Live file.
    The finder never picks it by itself: it belongs to that workbench, and a
    command that wants it names it. Recognizing it means saying so, not
    connecting to it.
    """
    p = Path(path)
    return p.with_name(p.name + ".ui")


def status_of(path):
    """(status, info) of a Hub file: one of missing/empty/broken/stale/unreachable/live.

    "live" means the process is still there AND its port answers: a file whose
    number now belongs to another program, or whose Hub never finished
    starting, is unreachable, not live. info is the parsed file when there is
    one, else None.
    """
    p = Path(path)
    if not p.exists():
        return "missing", None
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return "unreadable", None
    if not text.strip():
        return "empty", None
    try:
        info = json.loads(text)
    except ValueError:
        return "broken", None
    if not isinstance(info, dict) or not isinstance(info.get("pid"), int) or isinstance(info.get("pid"), bool):
        return "broken", info
    try:
        os.kill(info["pid"], 0)
    except ProcessLookupError:
        return "stale", info
    except PermissionError:
        pass                                    # exists, just not ours to signal: the port decides
    port = info.get("port")
    host = info.get("host") or "127.0.0.1"
    if not isinstance(port, int) or isinstance(port, bool):
        return "broken", info
    try:
        socket.create_connection((host, port), timeout=2).close()
    except OSError:
        return "unreachable", info
    return "live", info


def is_live(path):
    """This file names a Hub that is really there (process alive, port answering)."""
    try:
        return status_of(path)[0] == "live"
    except OSError:
        return False


def _revive_hint(path):
    """How to bring this file back: every Hub start rewrites its own file, so nobody deletes anything by hand."""
    from hub.deploystate import default_state_dir
    if Path(path) == default_state_dir() / "hub.json":
        return T("cli.hubfile.revive_production", path=path)
    if Path(path) == DEFAULT:
        return T("cli.hubfile.revive_foreground", path=path)
    return T("cli.hubfile.revive_named", path=path)


def _message(path, status, info, is_named):
    p = Path(path)
    if status == "missing":
        if is_named:
            return T("cli.hubfile.named_missing", path=p)
        return T("cli.hubfile.no_hub", path=p)
    if status == "stale" and info is not None and info.get("mode") == "production":
        msg = T("cli.hubfile.stale_production", path=p, pid=info.get("pid"))
    elif status == "unreachable":
        msg = T("cli.hubfile.unreachable", path=p, pid=info.get("pid") if info else "?",
                host=(info.get("host") if info else None) or "127.0.0.1",
                port=info.get("port") if info else "?")
    else:
        if status == "empty":
            base = T("cli.hubfile.empty", path=p)
        elif status == "stale":
            base = T("cli.hubfile.stale", path=p, pid=info.get("pid") if info else "?")
        else:                                   # broken, unreadable
            base = T("cli.hubfile.broken", path=p)
        msg = "%s %s" % (base, _revive_hint(p))
    if is_named:
        msg = "%s %s" % (msg, T("cli.hubfile.named_note", path=p))
    return msg


def resolve(a):
    """The Hub connection file for these args: the one rule every command uses.

    Precedence: a --hub-file flag, then an explicit --state-dir flag, then a
    WEAVE_HUB_FILE from the environment, then an EDGEWEAVE_STATE_DIR from the
    environment. A named file (flag or environment) is always used as-is and
    never replaced by another one. Otherwise the Live Hub's file when a live
    Hub has it, else the foreground Hub's default file; a leftover file names
    itself, with how to revive it.
    """
    if getattr(a, "hub_file", None):
        return HubPath(Path(getattr(a, "hub_file")), True)
    if getattr(a, "state_dir", None):
        return HubPath(_live_hub_file(a), False)
    n = named(a)
    if n is not None:
        return HubPath(n, True)
    if os.environ.get("EDGEWEAVE_STATE_DIR"):
        return HubPath(_live_hub_file(a), False)
    live = _live_hub_file(a)
    if is_live(live):
        return HubPath(live, False)
    if is_live(DEFAULT):
        return HubPath(DEFAULT, False)
    if Path(live).exists():
        return HubPath(live, False)
    return HubPath(DEFAULT, False)


def choice_note(a):
    """A sentence naming the Hub a command picked, when it picked one of several live ones; else None."""
    if named(a) is not None:
        return None
    if getattr(a, "state_dir", None) or os.environ.get("EDGEWEAVE_STATE_DIR"):
        return None
    live = _live_hub_file(a)
    if live == DEFAULT:
        return None
    if not is_live(live):
        return None
    note = None
    if is_live(DEFAULT):
        note = T("cli.hubfile.both_live", live=live, fore=DEFAULT)
    ui = ui_beside(live)
    if is_live(ui):
        ui_note = T("cli.hubfile.ui_also_live", live=live, ui=ui)
        note = ui_note if note is None else "%s %s" % (note, ui_note)
    return note


def read_for(a):
    """read() the connection file of these args (NoHub names the file that was tried)."""
    return read(resolve(a))


def write(info, path=DEFAULT):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")          # who reads it finds the old file or the new one, never a part
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(info, f)
    os.replace(tmp, path)


def remove(path=DEFAULT):
    try:
        Path(path).unlink()
    except FileNotFoundError:
        pass


def read_raw(path=DEFAULT):
    """Parse the file without the pid-alive check (None when missing or unparsable).

    Ownership decisions need the raw claim: a production Hub that is momentarily down still owns
    its file, and a workbench's own Hub must never overwrite or delete it.
    """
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
    has since written (the production hubfile above all).
    """
    info = read_raw(path)
    if info is not None and info.get("pid") == pid and info.get("port") == port and port is not None:
        remove(path)
        return True
    return False


def read(path=DEFAULT):
    p = Path(path)
    is_named = getattr(path, "named", False)
    status, info = status_of(p)
    if status == "live":
        info["_path"] = str(p)               # where a later handshake failure points the plain message
        return info
    msg = _message(p, status, info, is_named)
    if not is_named and is_live(ui_beside(p)):
        # The Live Hub is gone but the workbench's own Hub runs: name it as
        # an explicit choice, never connect to it quietly.
        msg = "%s %s" % (msg, T("cli.hubfile.ui_instead", ui=ui_beside(p)))
    raise NoHub(msg)


async def tool_client(info, name=None):
    """以「工具節點」身分連上 Hub（沒有能力、不進能力池），並訂閱目錄。"""
    from link import session as link_session
    c = Client(name or "cli-%d" % os.getpid(), "cli", [], info["token"])
    try:
        await c.connect(info["host"], info["port"])
    except ConnectionError as e:
        # `connect` raises the bare ConnectionError only when the far end speaks the protocol but does not
        # accept the announcement (a stale token: the Hub restarted with a new one after the file was written).
        # Transport failures are subclasses (refused, reset, ...): the port is dead or foreign, and fall through
        # to the message below. The token goes out inside the announcement, so only in the first case was it sent.
        await c.close()
        if type(e) is ConnectionError:
            raise NoHub(T("cli.hubfile.token_refused", host=info.get("host") or "127.0.0.1", port=info.get("port"),
                            path=info.get("_path") or DEFAULT, why=e)) from None
    except link_session.LinkReset as e:
        # The far end read the announcement and answered with a reset: a token the Hub does not know
        # (SECURITY_ERROR) or an announcement that breaks the contract (REJECTED). Either way the token
        # already went out: this is a Hub refusing, not another program on the port.
        await c.close()
        if not e.local and e.reason in (wire.RESET_SECURITY_ERROR, wire.RESET_REJECTED):
            raise NoHub(T("cli.hubfile.token_refused", host=info.get("host") or "127.0.0.1", port=info.get("port"),
                            path=info.get("_path") or DEFAULT,
                            why=wire.RESET_NAMES.get(e.reason, hex(e.reason)))) from None
    except (OSError, ValueError, asyncio.TimeoutError, link_session.LinkClosed):
        await c.close()
    else:
        await c.watch_directory()
        return c
    # The port answers but it is not this Hub: another program owns it (a reused pid+port of a leftover
    # file). The token goes out only inside the handshake's manifest, so it was never sent.
    raise NoHub(T("cli.hubfile.not_a_hub", host=info.get("host") or "127.0.0.1", port=info.get("port"),
                    path=info.get("_path") or DEFAULT, pid=info.get("pid"))) from None
