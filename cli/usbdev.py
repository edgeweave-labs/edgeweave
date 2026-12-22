"""weave device usb: use a device through its USB cable while Debug Mode was opened on it (sysapp settings, 省電). No Hub, no network and no key: whoever holds the device opens it there, and only then does it answer.
What the device lets a computer do is its own list (the SDK's firmware/ew_system/usb_remote.c, docs/design/usb-debug.md there); the frames are link/usbdebug.py. This file is words, files and waiting.
Flashing is not here: `weave device flash` uses the same cable and works whether Debug Mode is on or not."""
import hashlib
import json
import time
from pathlib import Path

from cli.lang import T
from link.usbdebug import Client, UsbDebugError
from link.usbport import Port, PortBusy

NATIVE = "usb-espressif_usb_jtag"           # the name of the chip's own USB port under /dev/serial/by-id: the line Debug Mode answers on (a bridge chip's is another one)
HOW = ("click", "long", "down", "up")
PERMISSIONS = ("auto", "ask", "deny")
BACK_S = 60.0


class Refused(Exception):
    """A sentence for the user."""


def pick(ports, wanted=None):
    """The port to open. One device on USB needs no --port; with several nobody guesses."""
    if wanted:
        return wanted
    mine = [p["path"] for p in ports if (p.get("by_id") or "").lower().startswith(NATIVE)]
    if len(mine) == 1:
        return mine[0]
    if mine:
        raise Refused(T("cli.usb.err.many", ports=T("cli.list_sep").join(mine)))
    raise Refused(T("cli.usb.err.no_port"))


def connect(path, on_log=None):
    try:
        return Client(Port(path), on_log=on_log)
    except PortBusy:
        raise Refused(T("cli.usb.err.busy", port=path)) from None
    except OSError as e:
        raise Refused(T("cli.usb.err.open", port=path, error=e.strerror or str(e))) from None


def value_for(item, text):
    """The value of a setting from what was typed, by the setting's own kind."""
    kind = item.get("kind")
    if kind == "toggle":
        low = text.lower()
        if low in ("on", "true", "yes", "1"):
            return True
        if low in ("off", "false", "no", "0"):
            return False
        raise Refused(T("cli.usb.err.toggle", key=item["key"]))
    if kind == "number":
        try:
            return float(text) if "." in text else int(text)
        except ValueError:
            raise Refused(T("cli.usb.err.number", key=item["key"])) from None
    if kind == "choice" and text not in item.get("options", [text]):
        raise Refused(T("cli.usb.err.choice", key=item["key"], options=T("cli.list_sep").join(item["options"])))
    return text


def swipe_points(x1, y1, x2, y2, steps):
    return [(x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps) for i in range(1, steps + 1)]


def swipe(c, x1, y1, x2, y2, ms, sleep=time.sleep):
    steps = max(4, min(40, ms // 20))
    r = c.call("usb.debug", "touch", {"kind": "down", "x": x1, "y": y1})
    for x, y in swipe_points(x1, y1, x2, y2, steps):
        sleep(ms / steps / 1000.0)
        r = c.call("usb.debug", "touch", {"kind": "move", "x": x, "y": y})
    return c.call("usb.debug", "touch", {"kind": "up", "x": x2, "y": y2}) or r


def revision(files):
    """The name of what is installed: 40 hex digits like a commit, made from the content (a folder need not be a repository)."""
    h = hashlib.sha256()
    for path, data in sorted(files.items()):
        h.update(b"%d %s %d\0" % (len(path), path.encode(), len(data)) + data)
    return h.hexdigest()[:40]


def pack(folder):
    from hub import apppack
    sub = Path(folder).resolve()
    if not (sub / "app.toml").is_file():
        raise Refused(T("cli.usb.err.no_app", path=folder))
    try:
        rev = revision(apppack.pack(sub))
        return sub.name, rev, apppack.pack(sub, rev)
    except apppack.PackError as e:
        raise Refused(str(e)) from None


def permissions(rows):
    out = {}
    for row in rows or []:
        cls, _, choice = row.partition("=")
        if not cls or choice not in PERMISSIONS:
            raise Refused(T("cli.usb.err.perm", choices="/".join(PERMISSIONS)))
        out[cls] = choice
    return out


def log_lines(c, count):
    """The last `count` lines the device still holds: [{"seq", "text"}], and the epoch and the number to go on from."""
    r = c.call("sys.log", "tail", {"after": -1, "epoch": 0, "lines": 1})
    epoch, last = r["epoch"], r["next"]
    out, after = [], max(0, last - count)
    while after < last:
        r = c.call("sys.log", "tail", {"after": after, "epoch": epoch, "lines": 40})
        out += r["lines"]
        if not r["lines"] or r["next"] <= after:
            break
        after = r["next"]
    return out[-count:]


def wait_back(path, wait=BACK_S, clock=time.monotonic, sleep=time.sleep):
    """After a restart was asked for: the hello of the new boot. The evidence is the device's own uptime, shorter than the time since the question (a boot id is not: every connection to the Hub makes one). The
    port goes away and comes back meanwhile."""
    asked, why = clock(), ""
    while clock() < asked + wait:
        sleep(0.5)
        try:
            c = connect(path)
        except Refused as e:
            why = str(e)
            continue
        try:
            h = c.call("usb.debug", "hello", timeout=5.0)
            if h["uptime_ms"] < (clock() - asked) * 1000:
                return h
            why = T("cli.usb.err.same_boot")
        except UsbDebugError as e:
            why = T("cli.usb.err.silent") if e.code == "no_answer" else str(e)
        except OSError as e:
            why = e.strerror or str(e)
        finally:
            c.io.close()
    raise Refused(T("cli.usb.err.not_back", n=int(wait), why=why))


# ---------------------------------------------------------------- the command line

def add_arguments(q):
    q.add_argument("--port", default=None, help=T("cli.usb.h_port"))
    vs = q.add_subparsers(dest="usb_cmd", required=True, metavar="ACTION")

    def mk(name, *args):
        v = vs.add_parser(name, help=T("cli.usb.act." + name))
        v.add_argument("--json", action="store_true", default=__import__("argparse").SUPPRESS)
        v.add_argument("--port", default=__import__("argparse").SUPPRESS, help=T("cli.usb.h_port"))
        for flags, kw in args:
            v.add_argument(*flags, **kw)
        return v
    mk("status")
    mk("shot", (("--out", "-o"), dict(default=None, help=T("cli.usb.a_out"))))
    mk("key", (("key",), dict(help=T("cli.usb.a_key"))), (("--how",), dict(choices=HOW, default="click", help=T("cli.usb.a_how"))))
    mk("tap", (("x",), dict(type=int)), (("y",), dict(type=int)))
    mk("swipe", *(((n,), dict(type=int)) for n in ("x1", "y1", "x2", "y2")), (("--ms",), dict(type=int, default=300, help=T("cli.usb.a_ms"))))
    mk("log", (("--follow", "-f"), dict(action="store_true", help=T("cli.usb.a_follow"))), (("--lines", "-n"), dict(type=int, default=100, help=T("cli.usb.a_lines"))))
    mk("apps")
    mk("launch", (("app",), dict(help=T("cli.usb.a_app"))))
    mk("stop")
    mk("install", (("folder",), dict(help=T("cli.usb.a_folder"))), (("--target",), dict(choices=("sd", "internal"), default="sd", help=T("cli.usb.a_target"))),
       (("--permission",), dict(action="append", metavar="CLASS=auto|ask|deny", help=T("cli.usb.a_perm"))))
    mk("remove", (("app",), dict(help=T("cli.usb.a_app"))))
    mk("rollback", (("app",), dict(help=T("cli.usb.a_app"))))
    mk("settings", (("app",), dict(nargs="?", default=None, help=T("cli.usb.a_setapp"))))
    mk("set", (("key",), dict(help=T("cli.usb.a_setkey"))), (("value",), dict(help=T("cli.usb.a_setvalue"))), (("--app",), dict(default=None, help=T("cli.usb.a_setapp"))))
    mk("lock")
    mk("unlock")
    mk("sleep", (("seconds",), dict(type=int, help=T("cli.usb.a_seconds"))))
    mk("reboot", (("--wait",), dict(type=float, default=BACK_S, help=T("cli.usb.a_wait"))))
    mk("off")
    mk("call", (("kind",), {}), (("method",), {}), (("args",), dict(nargs="?", default="{}", help=T("cli.usb.a_args"))))


def _state(rep, r):
    if r.get("locked"):
        rep.say(T("cli.usb.locked"))


def do(a, c, rep, path):
    cmd = a.usb_cmd
    if cmd == "status":
        h = c.call("usb.debug", "hello")
        st, dbg = c.call("sys.status", "get"), c.call("sys.debug", "status")
        rep.data.update(hello=h, status=st, debug=dbg, port=path)
        rep.say(T("cli.usb.status1", name=h["name"], version=h["version"], node=h["node_id"], boots=st.get("boots", 0), port=path))
        rep.say(T("cli.usb.status2", app=h["foreground"] or "-", state=T("cli.usb.word_locked" if h["locked"] else "cli.usb.word_unlocked"), battery=st.get("battery", -1)))
        rep.say(T("cli.usb.status_power") if dbg.get("on_power") else T("cli.usb.status_battery", n=dbg.get("budget_left_min", 0)))
    elif cmd == "shot":
        from cli import shot
        h = c.call("usb.debug", "hello")
        s = c.call("display.scene", "snapshot")
        node = {"name": h["name"], "node_id": s["node_id"], "boot_id": s["boot_id"]}
        out = Path(a.out or "usb-shot.png")
        ev = shot.save(s, node, out)
        if not ev["sha256_verified"]:
            raise Refused(T("cli.usb.err.damaged"))
        rep.data.update(ev)
        rep.say(T("cli.usb.shot", png=out, w=s["width"], h=s["height"], app=h["foreground"] or "-"))
        _state(rep, h)
    elif cmd == "key":
        r = c.call("usb.debug", "key", {"key": a.key, "how": a.how})
        rep.say(T("cli.usb.key", key=a.key, how=a.how))
        _state(rep, r)
    elif cmd == "tap":
        r = c.call("usb.debug", "touch", {"kind": "tap", "x": a.x, "y": a.y})
        rep.say(T("cli.usb.tap", x=a.x, y=a.y))
        _state(rep, r)
    elif cmd == "swipe":
        swipe(c, a.x1, a.y1, a.x2, a.y2, max(80, min(5000, a.ms)))
        rep.say(T("cli.usb.swipe", a="%d,%d" % (a.x1, a.y1), b="%d,%d" % (a.x2, a.y2)))
    elif cmd == "apps":
        rows, have = c.call("sys.apps", "list")["apps"], {x["id"]: x for x in c.installed()}
        rep.data.update(apps=rows, installed=list(have.values()))
        for x in rows:
            i = have.get(x["id"])
            rep.say("%-16s %s%s" % (x["id"], x.get("name", ""), "" if i is None else "  (%s, %s)" % (i["version"] or i["rev"][:8], i["store"])))
    elif cmd in ("launch", "stop"):
        r = c.call("sys.apps", cmd, {"id": a.app} if cmd == "launch" else {})
        rep.data.update(r)
        rep.say(T("cli.usb.front", app=r["foreground"] or "-"))
    elif cmd == "install":
        name, rev, files = pack(a.folder)
        got = c.install(name, rev, files, target=a.target, perms=permissions(a.permission))
        rep.data.update(got)
        rep.say(T("cli.usb.installed", app=name, version=got["version"] or rev[:8], store=got["store"], n=sum(len(b) for b in files.values())))
    elif cmd in ("remove", "rollback"):
        c.call("sys.install", cmd, {"id": a.app})
        c.settled()
        now = next((x for x in c.installed() if x["id"] == a.app), None)
        if cmd == "remove" and now is not None:
            raise Refused(T("cli.usb.err.still_there", app=a.app))
        rep.data.update(app=a.app, installed=now)
        rep.say(T("cli.usb.removed", app=a.app) if now is None else T("cli.usb.rolled_back", app=a.app, version=now["version"] or now["rev"][:8]))
    elif cmd == "settings":
        r = c.call("sys.settings", "app", {"id": a.app}) if a.app else c.call("sys.settings", "system")
        rep.data.update(r)
        for i in r.get("items") or []:
            rep.say("%-12s %s = %s%s" % (i["key"], i.get("label", ""), json.dumps(i.get("value"), ensure_ascii=False), "  [%s]" % " | ".join(i["options"]) if i.get("options") else ""))
    elif cmd == "set":
        method, base = ("app_set", {"id": a.app}) if a.app else ("set", {})
        items = c.call("sys.settings", "app" if a.app else "system", base).get("items") or []
        item = next((i for i in items if i["key"] == a.key), None)
        if item is None:
            raise Refused(T("cli.usb.err.no_setting", key=a.key, keys=T("cli.list_sep").join(i["key"] for i in items)))
        c.call("sys.settings", method, dict(base, key=a.key, value=value_for(item, a.value)))
        rep.say(T("cli.usb.set", key=a.key))
    elif cmd in ("lock", "unlock"):
        c.call("usb.debug", cmd)
        end = time.monotonic() + 10.0
        while c.call("usb.debug", "hello")["locked"] != (cmd == "lock"):
            if time.monotonic() > end:
                raise Refused(T("cli.usb.err.lock"))
            time.sleep(0.2)
        rep.say(T("cli.usb.word_locked" if cmd == "lock" else "cli.usb.word_unlocked"))
    elif cmd == "sleep":
        c.call("usb.debug", "sleep", {"seconds": a.seconds})
        rep.say(T("cli.usb.sleep", n=a.seconds))
    elif cmd == "reboot":
        c.call("usb.debug", "restart")
        c.io.close()
        if a.wait <= 0:
            rep.say(T("cli.usb.restarting"))
        else:
            h = wait_back(path, a.wait)
            rep.data.update(hello=h)
            rep.say(T("cli.usb.back", s="%.1f" % (h["uptime_ms"] / 1000.0), version=h["version"]))
    elif cmd == "off":
        c.call("usb.debug", "off")
        rep.say(T("cli.usb.off"))
    elif cmd == "call":
        try:
            args = json.loads(a.args)
        except ValueError:
            args = None
        if not isinstance(args, dict):
            raise Refused(T("cli.usb.err.args"))
        r = c.call(a.kind, a.method, args)
        rep.data["result"] = r
        rep.say(json.dumps(r, ensure_ascii=False, indent=2, default=lambda o: {"bytes": len(o)} if isinstance(o, bytes) else str(o)))


def follow(a, c, out):
    for ln in log_lines(c, a.lines):
        out(ln["text"])
    if a.follow:
        while True:
            c.follow(1.0)


def run(a, ports):
    """`ports` lists the serial ports (cli/device.py list_ports)."""
    from cli.report import Report, die
    as_json = getattr(a, "json", False)

    def out(t):
        print(t.decode("utf-8", "replace") if isinstance(t, bytes) else t, flush=True)
    c = None
    try:
        path = pick(ports(), a.port)
        following = a.usb_cmd == "log" and a.follow
        c = connect(path, on_log=out if following else None)
        if a.usb_cmd == "log":
            follow(a, c, out)
            return 0
        rep = Report("device-usb-" + a.usb_cmd, as_json)
        do(a, c, rep, path)
        return rep.finish()
    except KeyboardInterrupt:
        return 0
    except Refused as e:
        return die(str(e), as_json, 1)
    except UsbDebugError as e:
        return die(T("cli.usb.err.silent") if e.code == "no_answer" and "on this port" in str(e) else str(e), as_json, 1)
    except OSError as e:
        return die(T("cli.usb.err.gone", error=e.strerror or str(e)), as_json, 1)
    finally:
        if c is not None:
            c.io.close()


