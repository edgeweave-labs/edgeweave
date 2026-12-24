"""weave device list | show | rename | remove | undo-remove | add — my devices on the Live Hub (the same calls the workbench's Devices page makes).

These verbs live in their own module and are attached to the existing `weave device` command (firmware build, flash, OTA...) by
`extend()`, so the firmware code in cli/device.py stays as it is. Words follow docs/reference/glossary.md; the language follows
EDGEWEAVE_LANG / LC_ALL / LANG (default English). The Hub answers with codes; the texts here come from the catalogs
(`dev.*` keys in i18n/<lang>/dev.json, shared with the workbench).

    weave device list [--json]
    weave device show <device>
    weave device rename <device> <new name>      (an empty name shows its own name again)
    weave device ble <device> [<address>]        (the Bluetooth address the BLE bridge reaches it at; no address clears it)
    weave device remove <device> [--yes]         (undoable for 30 days)
    weave device undo-remove <device>
    weave device add --model <id> (--existing <device> | --pair --id <id> | --usb --id <id>) [...]    (cli/adddevice.py)

<device> is the device's id or its name (case does not matter). Connection: the Live Hub's state directory (--state-dir or
EDGEWEAVE_STATE_DIR), like `weave deploy`.
"""
import argparse
import asyncio
import sys
import time
import unicodedata

import i18n

VERBS = ("list", "show", "rename", "ble", "remove", "undo-remove", "add")


def _t(key, **kw):
    return i18n.t(key, i18n.cli_lang(), **kw)


def extend(device_parser):
    """Add the verbs to the `weave device` parser built in cli/device.py."""
    ds = next(x for x in device_parser._actions if isinstance(x, argparse._SubParsersAction))

    def mk(name, help_key):
        q = ds.add_parser(name, help=_t(help_key))
        q.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=_t("dev.cli.json"))
        q.add_argument("--state-dir", default=None, metavar="DIR", help=_t("dev.cli.state_dir"))
        return q
    q = mk("list", "dev.cli.help_list")
    q.add_argument("--trial", action="store_true", help=_t("dev.cli.list_trial"))
    q = mk("show", "dev.cli.help_show")
    q.add_argument("device", help=_t("dev.cli.arg_device"))
    q = mk("rename", "dev.cli.help_rename")
    q.add_argument("device", help=_t("dev.cli.arg_device"))
    q.add_argument("name", nargs="*", help=_t("dev.cli.arg_name"))
    q = mk("ble", "dev.cli.help_ble")
    q.add_argument("device", help=_t("dev.cli.arg_device"))
    q.add_argument("address", nargs="?", default=None, help=_t("dev.cli.arg_ble_address"))
    q = mk("remove", "dev.cli.help_remove")
    q.add_argument("device", help=_t("dev.cli.arg_device"))
    q.add_argument("--yes", action="store_true", help=_t("dev.cli.arg_yes"))
    q = mk("undo-remove", "dev.cli.help_restore")
    q.add_argument("device", help=_t("dev.cli.arg_device"))
    q = mk("add", "dev.cli.help_add")
    q.add_argument("--model", required=True, help=_t("dev.cli.add.model"))
    q.add_argument("--id", default=None, help=_t("dev.cli.add.id"))
    q.add_argument("--label", default=None, help=_t("dev.cli.add.label"))
    q.add_argument("--existing", default=None, metavar="DEVICE", help=_t("dev.cli.add.existing"))
    q.add_argument("--pair", action="store_true", help=_t("dev.cli.add.pair"))
    q.add_argument("--usb", action="store_true", help=_t("dev.cli.add.usb"))
    q.add_argument("--port", default=None, help=_t("dev.cli.add.port"))
    q.add_argument("--wifi-ssid", default=None, help=_t("dev.cli.add.wifi_ssid"))
    q.add_argument("--wifi-password-env", default=None, metavar="VAR", help=_t("dev.cli.add.wifi_env"))
    q.add_argument("--no-check", action="store_true", help=_t("dev.cli.add.no_check"))
    q.add_argument("--execute", action="store_true", help=_t("dev.cli.add.execute"))
    q.add_argument("--wait", type=int, default=120, help=_t("dev.cli.add.wait"))


# ------------------------------------------------------------------ words for a device's state (shared logic with the workbench)

def duration(sec):
    sec = max(0, int(sec))
    if sec < 90:
        return _t("dev.dur.sec", n=max(1, sec))
    if sec < 5400:
        return _t("dev.dur.min", n=round(sec / 60))
    if sec < 172800:
        return _t("dev.dur.hour", n=round(sec / 3600))
    return _t("dev.dur.day", n=round(sec / 86400))


def hhmm(ts):
    return time.strftime("%H:%M", time.localtime(ts))


def state_text(d, now):
    """One short phrase: Online / Asleep, next wake 07:00 / Offline for 3 h ..."""
    if d["online"]:
        return _t("dev.state.online")
    if d["sleepy"]:
        if d["link"] == "lost":
            return _t("dev.state.lost")
        if d["link"] == "overdue":
            return _t("dev.state.overdue", time=hhmm(d["next_wake_at"])) if d["next_wake_at"] else _t("dev.state.lost")
        return _t("dev.state.asleep", time=hhmm(d["next_wake_at"])) if d["next_wake_at"] else _t("dev.state.asleep_unknown")
    return _t("dev.state.offline_for", dur=duration(now - d["last_seen_at"])) if d["last_seen_at"] else _t("dev.state.offline")


def shown_name(d):
    return d["label"] or d["name"]


def _width(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _pad(s, n):
    return s + " " * max(0, n - _width(s))


def table(rows):
    widths = [max(_width(r[i]) for r in rows) for i in range(len(rows[0]))]
    return ["  ".join(_pad(c, widths[i]) for i, c in enumerate(r)).rstrip() for r in rows]


def board_name(board):
    try:
        from plugins.library import load_board
        return load_board(board).get("name", board)
    except (OSError, ValueError, FileNotFoundError):
        return board


def app_text(a):
    """clock v1.3 (the app's own version when it has one; the commit id is for `show`)."""
    return a["app"] + (" v" + a["app_version"].lstrip("vV") if a.get("app_version") else "")


def battery_text(d):
    b = d.get("battery")
    return "%g%%" % b["value"] if b else "—"


# ------------------------------------------------------------------ talking to the Hub

def _state_dir(a):
    from cli import deploy
    return deploy.state_dir_of(a)


async def call(a, method, args=None, timeout=60.0):
    from cli import hubfile
    from hub.client import RpcError
    path = a.hub_file if a.hub_file != str(hubfile.DEFAULT) else str(_state_dir(a) / "hub.json")
    c = await hubfile.tool_client(hubfile.read(path))
    try:
        try:
            return await c.rpc(c.hub_id, "devices", method, args or {}, timeout=timeout)
        except RpcError as e:
            if "no_such_capability" in str(e) or "no_such_method" in str(e):
                raise RuntimeError(_t("dev.cli.not_live")) from None
            raise
    finally:
        await c.close()


def find(listing, ref):
    """The device whose id or name is `ref` (case does not matter); None when there is none or the name is ambiguous."""
    want = ref.casefold()
    hits = [d for d in listing["devices"] if d["name"].casefold() == want] or [d for d in listing["devices"] if (d["label"] or "").casefold() == want]
    return hits[0] if len(hits) == 1 else None


def reason_text(code, d=None, extra=None):
    """The words for a Hub answer's code (the Hub's own `message` is English and meant for logs)."""
    name = shown_name(d) if d else ""
    key = "dev.err." + str(code)
    text = _t(key, name=name, apps=", ".join(a["app"] for a in (d or {}).get("apps", [])), max=40)
    return text if text != key else _t("dev.err.other")


# ------------------------------------------------------------------ the verbs

def run(a, die, Report):
    from cli import hubfile
    as_json = getattr(a, "json", False)
    try:
        return asyncio.run(_run(a, die, Report, as_json))
    except (hubfile.NoHub, ConnectionError, OSError, FileNotFoundError, RuntimeError, asyncio.TimeoutError) as e:
        return die(str(e) or e.__class__.__name__, as_json, 1)
    except ValueError as e:
        return die(str(e), as_json, 1)


async def connect(a):
    from cli import hubfile
    path = a.hub_file if a.hub_file != str(hubfile.DEFAULT) else str(_state_dir(a) / "hub.json")
    return await hubfile.tool_client(hubfile.read(path))


async def _run(a, die, Report, as_json):
    rep = Report("device " + a.dev_cmd, as_json)
    if a.dev_cmd == "add":
        from cli import adddevice
        return await adddevice.cli_add(a, rep, lambda: connect(a))
    listing = await call(a, "list")
    now = listing["now"]
    if a.dev_cmd == "list":
        if not getattr(a, "trial", False):           # a trial device is an app's copy, not a device of yours: shown only when asked for
            listing = {**listing, "devices": [d for d in listing["devices"] if not d.get("owner")]}
        return _list(rep, listing, now)
    d = find(listing, a.device)
    if d is None:
        gone = next((x for x in listing["removed"] if x["name"].casefold() == a.device.casefold()), None) if a.dev_cmd == "undo-remove" else None
        if gone is None:
            rep.fail(_t("dev.cli.not_found", ref=a.device))
            return rep.finish()
    if a.dev_cmd == "show":
        return _show(rep, d, now)
    if a.dev_cmd == "rename":
        new = " ".join(a.name).strip()
        r = await call(a, "rename", {"node": d["name"], "name": new})
        if r["ok"]:
            rep.say(_t("dev.ok.renamed", name=d["name"], label=new) if new and new != d["name"] else _t("dev.ok.renamed_reset", name=d["name"]))
        else:
            rep.fail(reason_text(r["code"], d))
        rep.data["result"] = r
        return rep.finish()
    if a.dev_cmd == "ble":
        r = await call(a, "ble", {"node": d["name"], "address": a.address or ""})
        if r["ok"]:
            rep.say(_t("dev.ok.ble_set", name=shown_name(d), address=(r.get("device") or {}).get("ble") or a.address) if a.address else _t("dev.ok.ble_cleared", name=shown_name(d)))
        else:
            rep.fail(reason_text(r["code"], d))
        rep.data["result"] = r
        return rep.finish()
    if a.dev_cmd == "remove":
        if d["why_not"]:
            rep.fail(_t("dev.cli.cannot_remove", name=shown_name(d)))
            for w in d["why_not"]:
                rep.fail("  - " + reason_text(w, d))
            return rep.finish()
        if not a.yes:
            if sys.stdin.isatty() and not as_json:
                if input(_t("dev.cli.confirm_remove", name=shown_name(d), days=listing["retention_days"]) + " [y/N] ").strip().lower() not in ("y", "yes"):
                    rep.say(_t("dev.cli.cancelled"))
                    return rep.finish()
            else:
                rep.fail(_t("dev.cli.need_yes", name=shown_name(d)))
                return rep.finish()
        r = await call(a, "remove", {"node": d["name"]})
        if r["ok"]:
            rep.say(_t("dev.ok.removed", name=shown_name(d), until=time.strftime("%Y-%m-%d", time.localtime(r["restorable_until"])), days=listing["retention_days"]))
            rep.say(_t("dev.cli.restore_hint", name=d["name"]))
        else:
            rep.fail(reason_text(r["code"], d))
        rep.data["result"] = r
        return rep.finish()
    if a.dev_cmd == "undo-remove":
        r = await call(a, "restore", {"node": (d or gone)["name"]})
        if r["ok"]:
            rep.say(_t("dev.ok.restored", name=(d or gone)["name"]))
        else:
            rep.fail(reason_text(r["code"]))
        rep.data["result"] = r
        return rep.finish()
    return die("?", as_json, 2)


def is_service(d):
    """A host service: a device without a screen. The workbench's Devices page keeps them apart from "my devices" the same way."""
    return not any(c["kind"] == "display.scene" for c in d.get("caps") or [])


def ble_problem_text(d):
    """The plain-words reason a device has no registered Bluetooth address; None when it has no problem."""
    p = d.get("ble_problem")
    if not p:
        return None
    key = "dev.ble.why." + str(p.get("code"))
    why = _t(key, other=p.get("other") or "", address=p.get("address") or "")
    return why if why != key else _t("dev.ble.why.no_address")


def refused_text(d):
    """What the Hub refused of this device and which side needs an update, in plain words; None when nothing was refused (the same sentences as the workbench's refusedText)."""
    x = d.get("refused")
    if not x:
        return None
    sep = _t("cli.list_sep")

    def which(update, kinds=()):
        return _t("dev.refused." + ("unreadable" if x["declared"] is None else update), declared=x["declared"], hub=x["hub"], kinds=sep.join(kinds))
    if x["what"] != "caps":
        return _t("dev.refused.whole") + " " + which(x["update"])
    groups = {}                                      # which side has to change -> its capabilities: an unknown kind is not a mistake, also when it stands next to one
    for c in x["caps"]:
        groups.setdefault(c["update"], []).append(c)
    return "\n".join(_t("dev.refused.caps", list=sep.join(c["id"] for c in cs)) + " " + which(up, dict.fromkeys(c["kind"] for c in cs)) for up, cs in groups.items())


def _list(rep, listing, now):
    devs = listing["devices"]
    services = [d for d in devs if d["added"] and is_service(d)]
    added = [d for d in devs if d["added"] and not is_service(d)]
    todo = [d for d in devs if not d["added"] and not is_service(d)]
    refused = [d for d in devs if d.get("refused")]
    rep.data.update(devices=devs, removed=listing["removed"])
    if not devs:
        rep.say(_t("dev.cli.none"))
    if added:
        rows = [[_t("dev.col.name"), _t("dev.col.model"), _t("dev.col.state"), _t("dev.col.battery"), _t("dev.col.firmware"), _t("dev.col.apps")]]
        for d in added:
            rows.append([shown_name(d), board_name(d["board"]), state_text(d, now), battery_text(d),
                         (d.get("firmware") or {}).get("version", "—"), ", ".join(app_text(x) for x in d["apps"]) or "—"])
        rep.say(_t("dev.cli.my_devices", n=len(added)))
        for line in table(rows):
            rep.say("  " + line)
        for d in added:
            if d.get("ble_problem"):
                rep.say("  %s: %s%s" % (shown_name(d), _t("dev.ble.nohint"), _t("cli.device.paren", text=ble_problem_text(d))))
    if services:
        rep.say(_t("dev.cli.services", n=len(services)))
        for d in services:
            rep.say("  %s  (%s)" % (shown_name(d), state_text(d, now)))
    if todo:
        rep.say(_t("dev.cli.not_added", n=len(todo)))
        for d in todo:
            rep.say("  %s  (%s, %s)" % (shown_name(d), board_name(d["board"]), state_text(d, now)))
    if refused:
        rep.say(_t("dev.refused.title", n=len(refused)))
        for d in refused:
            rep.say("  %s: %s" % (shown_name(d), refused_text(d).replace("\n", "\n    ")))
    if listing["removed"]:
        rep.say(_t("dev.cli.removed_list", n=len(listing["removed"])))
        for x in listing["removed"]:
            rep.say("  %s  (%s)" % (x["label"] or x["name"], _t("dev.cli.until", date=time.strftime("%Y-%m-%d", time.localtime(x["restorable_until"])))))
    return rep.finish()


def _show(rep, d, now):
    rep.data["device"] = d
    rep.say("%s%s" % (shown_name(d), "  (%s)" % d["name"] if d["label"] else ""))
    rows = [(_t("dev.col.model"), board_name(d["board"])), (_t("dev.col.state"), state_text(d, now) + ("" if d["added"] else "  (%s)" % _t("dev.not_added"))),
            (_t("dev.col.battery"), battery_text(d)), (_t("dev.col.firmware"), (d.get("firmware") or {}).get("version", "—")),
            (_t("dev.col.apps"), ", ".join("%s %s" % (x["app"], x["short"] or "") for x in d["apps"]).strip() or "—"),
            (_t("dev.col.ble"), (d.get("ble") or ("—  (%s)" % _t("dev.ble.unregistered", name=d["name"]) if not d.get("ble_problem") else "—")) + ("  (%s)" % _t("dev.ble.device") if d.get("ble") and d.get("ble_source") == "device" else "")
             + ("  (%s)" % _t("dev.ble.manual_was", address=d["ble_manual"]) if d.get("ble") and d.get("ble_source") == "device" and d.get("ble_manual") else "")),
            (_t("dev.col.removable"), _t("dev.yes") if d["removable"] else _t("dev.no") + "  (%s)" % "; ".join(reason_text(w, d) for w in d["why_not"]))]
    w = max(_width(k) for k, _ in rows)
    for k, v in rows:
        rep.say("  %s  %s" % (_pad(k, w), v))
    if d.get("ble_problem"):
        rep.say("  %s%s" % (_t("dev.ble.nohint"), _t("cli.device.paren", text=ble_problem_text(d))))
    if d.get("refused"):
        x = d["refused"]
        rep.say("  " + refused_text(d).replace("\n", "\n  "))
        for line in [x["reason"]] if x["what"] == "device" else ["%s: %s" % (c["id"], c["reason"]) for c in x["caps"]]:
            rep.say("  " + _t("dev.refused.reason", reason=line))
    return rep.finish()
