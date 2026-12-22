"""weave deploy: install apps on the Live Hub and manage them; and weave hub --production: the Live Hub itself.

  weave deploy <app> --to <device> [--to <device> ...] [--version <commit>] [--replace] [--confirm <permission>] [--set key=value]
                                  install (no --to and installed before = keep the same devices; no --version = the latest commit of the app (see hub/deploysrc.resolve))
  weave deploy check <app> [--to ...] [--version ...]   only the checks before installing, no install
  weave deploy status [<app>] [--readback]           live status (--readback: read the picture back from online screens as evidence)
  weave deploy rollback <app> [--version <commit>]   go back to the previous version (or a recently installed one)
  weave deploy stop <app>                            stop (the devices keep their last picture)
  weave deploy retry <app>                           start the current version again after a fault or a stop
  weave deploy nodes                                 the devices the Live Hub knows: kind, online or not, who uses them
  weave deploy versions <app>                        installable versions and recently installed versions
  weave deploy set <app> key=value ... [--reset key] override settings (no new version)
  weave deploy node-kind <device> <fw-host|device|unknown>   register the kind of a device (simulated ones are recognised automatically)
  weave deploy schedule <device>/<capability> [--slot HH:MM-HH:MM=page,page] ... [--prev-key key --next-key key] [--page-sound on|off] [--replace] [--confirm permission]
                                  screen schedule: one screen changes app by time of day, a slot with two or more pages changes page with two keys
                                  (no --slot = show the current schedule; --clear [--keep app] = back to a single app)
                                  freeze slot: write freeze as the page (--slot 01:00-07:00=freeze): no app may draw in that time, the screen stays on its last
                                  picture and a sleeping device sleeps until the end of the slot

The connection info is in the state folder of the Live Hub (<state>/hub.json; --state-dir or the environment variable EDGEWEAVE_STATE_DIR; default ~/.local/state/edgeweave).
The output is a plain summary by default, --json is for agents; the full output is in out/logs/.
"""
import asyncio
import json
import os
import secrets
import signal
import time
from pathlib import Path

import plugins
from cli.lang import T
from i18n import cli_lang

ROOT = Path(__file__).resolve().parent.parent
SUBCOMMANDS = {"check", "status", "rollback", "stop", "remove", "retry", "nodes", "versions", "set", "node-kind", "schedule", "up"}
ALIASES = {"devices": "nodes", "device-kind": "node-kind"}      # the old names keep working; help and output use the glossary words
SUBCOMMANDS |= set(ALIASES)


def state_label(state, wake_at=None):
    """State code of an installed app on one device -> words of the glossary (waiting_wake: 'Updates when the device wakes (about 07:00)')."""
    if state == "waiting_wake":
        return T("cli.deploy.state.waiting_wake_at", time=_hhmm(wake_at)) if wake_at else T("cli.deploy.state.waiting_wake")
    return T("cli.deploy.state." + state) if state in ("running", "applying", "faulted", "stopped", "offline", "sleeping", "not_running") else state


def link_label(link):
    return T("cli.deploy.link." + link) if link in ("online", "sleeping", "overdue", "lost", "offline") else link


def cap_label(c):
    """Capability label from the kind (so it follows the language); a plugin's own kind keeps the label the Hub sent."""
    v = T("cli.cap." + c["kind"]) if c.get("kind") else None
    return c.get("label") or c.get("kind") if v is None or v == "cli.cap." + c["kind"] else v


def cap_label(c):
    """Capability label from the kind (so it follows the language); a plugin's own kind keeps the label the Hub sent."""
    v = T("cli.cap." + c["kind"]) if c.get("kind") else None
    return c.get("label") or c.get("kind") if v is None or v == "cli.cap." + c["kind"] else v


def kind_label(n):
    """Device kind code (sim / fw-host / device / unknown) -> glossary words; a kind this CLI does not know shows the Hub's label."""
    k = n.get("kind")
    return T("cli.deploy.kind." + k) if k in ("sim", "fw-host", "device", "unknown") else n.get("kind_label", k)


def add_parser(sub):
    p = sub.add_parser("deploy", help=T("cli.deploy.help"))
    p.add_argument("words", nargs="*", help=T("cli.deploy.help.words"))
    p.add_argument("--to", action="append", default=None, metavar=T("cli.deploy.meta.device"), help=T("cli.deploy.help.to"))
    p.add_argument("--version", default=None, metavar="commit", help=T("cli.deploy.help.version"))
    p.add_argument("--replace", action="store_true", help=T("cli.deploy.help.replace"))
    p.add_argument("--confirm", action="append", default=None, metavar=T("cli.deploy.meta.permission"), help=T("cli.deploy.help.confirm"))
    p.add_argument("--set", action="append", default=None, metavar=T("cli.deploy.meta.key_value"), help=T("cli.deploy.help.set"))
    p.add_argument("--reset", action="append", default=None, metavar=T("cli.deploy.meta.key"), help=T("cli.deploy.help.reset"))
    p.add_argument("--recheck", action="store_true", help=T("cli.deploy.help.recheck"))
    p.add_argument("--no-sim", action="store_true", help=T("cli.deploy.help.no_sim"))
    p.add_argument("--wait", type=float, default=None, metavar=T("cli.deploy.meta.seconds"), help=T("cli.deploy.help.wait"))
    p.add_argument("--readback", action="store_true", help=T("cli.deploy.help.readback"))
    p.add_argument("--slot", action="append", default=None, metavar=T("cli.deploy.meta.slot"), help=T("cli.deploy.help.slot"))
    p.add_argument("--prev-key", default=None, metavar=T("cli.deploy.meta.key"), help=T("cli.deploy.help.prev_key"))
    p.add_argument("--next-key", default=None, metavar=T("cli.deploy.meta.key"), help=T("cli.deploy.help.next_key"))
    p.add_argument("--page-sound", choices=("on", "off"), default=None, help=T("cli.deploy.help.page_sound"))
    p.add_argument("--clear", action="store_true", help=T("cli.deploy.help.clear"))
    p.add_argument("--delete-data", action="store_true", help=T("cli.deploy.help.delete_data"))
    p.add_argument("--keep", default=None, metavar="app", help=T("cli.deploy.help.keep"))
    p.add_argument("--limit", type=int, default=None, help=T("cli.deploy.help.limit"))
    p.add_argument("--state-dir", default=None, metavar=T("cli.meta.dir"), help=T("cli.deploy.help.state_dir"))


# ================================================================ 正式場 Hub（weave hub --production）

def state_dir_of(a):
    from hub.deploystate import default_state_dir
    return Path(a.state_dir).expanduser() if getattr(a, "state_dir", None) else default_state_dir()


def serve(a, die):
    from hub.deploystate import StateError, StateLocked
    try:
        return asyncio.run(_serve(a))
    except StateLocked as e:
        return die(str(e), a.json, 1)
    except StateError as e:
        return die(str(e), a.json, 1)
    except (ValueError, ConnectionError, OSError, plugins.PluginError) as e:
        return die(str(e), a.json, 1)


async def _serve(a):
    from cli import hubfile
    from hub import auth as hub_auth
    from hub.control import HubControl
    from hub.deploy import Deployer
    from hub.deploystate import StateDir
    from hub.hub import Hub
    from hub.perms import Policy
    from hub.trace import Trace
    modes = plugins.permission_modes()                   # a mistake in the setting stops the start: it must not turn into "auto"
    state = StateDir(state_dir_of(a))
    state.lock()
    trace = None
    hub = deployer = None
    try:
        lan_kw = {}
        if getattr(a, "listen_lan", None):
            host, _, lport = a.listen_lan.rpartition(":")
            hub_auth.check_listen(host, {"x": b""})
            from hub.devices import load_pairing
            keys = {**load_pairing(state.path), **hub_auth.keys_from_env(hub_auth.load_env(a.secrets))}      # keys made by `weave device add` / the workbench, then the secrets file
            lan_kw = {"keys": keys, "lan_listen": (host, int(lport or 0))}
        token = secrets.token_hex(16)
        tpath = state.new_trace_path()
        trace = Trace(tpath, max_events=5000)
        from hub.nightwash import NightWash
        hub = Hub(token, trace=trace, port=a.port, policy=Policy(modes, modes), night_wash=NightWash.from_env(state_path=state.path / "nightwash.json"), **lan_kw)   # 每天夜間洗白一次（hub/nightwash.py）
        await hub.start()
        control = HubControl(hub, state.path / "no-dev-apps")      # 正式場不跑開發目錄裡的 app：只有上線的版本
        from plugins import sources as plugin_sources
        if getattr(a, "workspace", None):
            srcs = [plugin_sources.workspace_source(Path(a.workspace).expanduser()), plugin_sources.examples_source()]
        else:
            srcs = plugin_sources.app_sources()
        deployer = Deployer(hub, state, sources=srcs)    # 工作區（每個 app 自己的 repo）、範例（平台 repo）
        control.extensions["deploy"] = deployer
        from hub.firmware import FirmwareManager
        fwmgr = FirmwareManager(hub, state.path / "firmware", state_dir=state.path)   # 韌體 OTA 公告在 <state>/firmware/latest.json
        control.extensions["firmware"] = fwmgr            # 裝置的更新畫面：有沒有新版、現在更新、取消（hub.firmware，hub/firmware.py）
        from hub.settle import HubSettle
        HubSettle(hub, fwmgr)                            # 節點醒來連上後，排隊的東西送完就告訴它「沒有更多了」（node.sleep.settled）
        from hub.nodehealth import NodeHealth
        NodeHealth(hub, state.path)                      # 節點異常重開機的證據在 <state>/nodes/<名稱>/resets.jsonl（weave device health 讀）
        from hub.opslog import OpsLog
        OpsLog(hub, state.path)                          # what the owner's tools did to each device: <state>/nodes/<device>/ops.jsonl (weave device ops reads it)
        await deployer.start()
        from hub.devices import Devices
        devices = Devices(deployer)                      # my devices: rename, remove (undoable), restore (hub/devices.py)
        control.extensions["devices"] = devices
        from hub.serialdecode import SerialDecode
        control.extensions["serial"] = SerialDecode(hub, control, state.path / "firmware")   # 序列埠當機文字解碼（hub.serial，hub/serialdecode.py）
        from hub.launcher import Launcher
        control.extensions["launcher"] = Launcher(hub, control)   # 啟動器型裝置的 app 管理（hub.launcher，hub/launcher.py）
        devices.expire()
        from hub.appinstall import AppInstaller
        control.extensions["apps"] = AppInstaller(deployer)   # apps on devices: catalogue, install, update, roll back, remove (hub/appinstall.py)
        info = {"host": "127.0.0.1", "port": hub.port, "token": token, "pid": os.getpid(), "mode": "production",
                "state_dir": str(state.path), "platform": hub.platform}
        if hub.lan_port:
            info.update(lan_host=hub.lan[0], lan_port=hub.lan_port)   # ble-bridge 要接這個（實體節點走 HMAC，不收 token）
        hubfile.write(info, state.hub_file)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        print(T("cli.deploy.serving", port=hub.port, state=state.path, trace=tpath), flush=True)
        if hub.lan_port:
            print(T("cli.hub.lan", host=hub.lan[0], port=hub.lan_port), flush=True)
        n = len(deployer.data["deployments"])
        print(T("cli.deploy.serving_apps", n=n), flush=True)
        await stop.wait()
    finally:
        if deployer is not None:
            await deployer.shutdown()
        if hub is not None:
            await hub.stop()
        if trace is not None:
            trace.close()
        try:
            hubfile.remove_if(state.hub_file, os.getpid(), hub.port if hub is not None else None)   # never delete a file another owner has since written
        except OSError:
            pass
        state.unlock()
    return 0


# ================================================================ 指令

async def rpc(a, method, args, timeout=180.0):
    from cli import hubfile
    args = {"lang": cli_lang(), **args}          # the Hub puts its sentences into our language
    from hub.client import RpcError
    path = a.hub_file if a.hub_file != str(hubfile.DEFAULT) else str(state_dir_of(a) / "hub.json")
    info = hubfile.read(path)
    c = await hubfile.tool_client(info)
    try:
        try:
            return await c.rpc(c.hub_id, "deploy", method, args, timeout=timeout)
        except RpcError as e:
            if "no_such_capability" in str(e) or "no_such_method" in str(e):
                raise RuntimeError(T("cli.deploy.not_live")) from None
            raise
    finally:
        await c.close()


def _hhmm(t):
    return time.strftime("%H:%M", time.localtime(t)) if t else "—"


def _ago(now, t):
    if not t:
        return "—"
    s = max(0, int(now - t))
    return T("cli.time.just_now") if s < 5 else T("cli.time.s_ago", n=s) if s < 90 else T("cli.time.m_ago", n=s // 60) if s < 5400 else T("cli.time.h_ago", n=s // 3600)


def _in(sec):
    if sec is None:
        return T("cli.time.unknown")
    return T("cli.time.s_in", n=sec) if sec < 90 else T("cli.time.m_in", n=(sec + 30) // 60) if sec < 5400 else T("cli.time.h_in", n=sec / 3600)


def lines_deployment(d, now):
    out = [T("cli.deploy.line.head", app=d["app"], short=d["short"], subject=d["subject"] or T("cli.deploy.no_subject"), state=state_label(d["state"])),
           "  " + d["headline"]]
    for t in d["targets"]:
        what = "%s (%s)" % (t["node"], kind_label(t))
        st = state_label(t["state"], t.get("next_wake_at"))
        extra = ""
        if t["state"] == "waiting_wake" or (t["asleep"] and t["state"] == "running"):
            extra = T("cli.deploy.line.asleep", when="%s (%s)" % (_hhmm(t["next_wake_at"]), _in(t["wake_in_seconds"])) if t["next_wake_at"] else T("cli.time.unknown"))
            if t["link"] in ("overdue", "lost"):
                extra += "  [%s]" % link_label(t["link"])
        out.append(T("cli.deploy.line.target", what=what, state=st, ago=_ago(now, t["last_update"]), extra=extra))
        ev = t.get("evidence")
        if ev and ev.get("sha256"):
            out.append(T("cli.deploy.line.evidence", ago=_ago(now, ev.get("at")), nid=ev["node_id"], boot=ev["boot_id"], sha=ev["sha256"][:16],
                         bad="" if ev.get("sha256_verified") else T("cli.deploy.hash_bad"),
                         real="" if ev.get("real_device") else T("cli.deploy.not_physical")))
            out.append(T("cli.deploy.line.image", png=ev["png"]))
        elif ev:
            out.append(T("cli.deploy.line.no_readback", reason=ev.get("reason")))
    if d.get("fault"):
        out.append(T("cli.deploy.line.fault", reason=d["fault"]["reason"], at=_hhmm(d["fault"]["at"])))
        for e in d["fault"].get("errors", [])[-3:]:
            out.append("    · " + e)
    labels = d["permissions"]["labels"]
    out.append(T("cli.deploy.line.perms", list=T("cli.list_sep").join(labels[p] for p in d["permissions"]["uses"]) or T("cli.none")))
    ov = d["settings"]["overrides"]
    if ov:
        out.append(T("cli.deploy.line.overrides", list=T("cli.list_sep").join("%s=%s" % kv for kv in sorted(ov.items()))))
    if d.get("previous"):
        out.append(T("cli.deploy.line.previous", short=d["previous"], app=d["app"]))
    return out


def lines_schedule(v):
    """一個螢幕排程的白話現況。"""
    now = v["now"]
    out = [T("cli.sched.head", screen=v["key"], time=now["time"], start=v["slots"][now["slot"]]["start"], end=v["slots"][now["slot"]]["end"])]
    for sl in v["slots"]:
        out.append("  %s-%s  %s%s" % (sl["start"], sl["end"], T("cli.sched.frozen_name") if sl.get("freeze") else " → ".join(sl["pages"]),
                                     T("cli.sched.now_mark") if sl["current"] else ""))
    page = now["page"]
    frozen = bool(v["slots"][now["slot"]].get("freeze"))
    if frozen:
        out.append(T("cli.sched.frozen_note"))
    else:
        out.append(T("cli.sched.showing", page=page or T("cli.sched.no_live_pages"),
                     pos=T("cli.sched.pos", i=now["index"] + 1, n=now["pages"]) if now["pages"] > 1 else ""))
    if v["on_screen"] and v["on_screen"] != page and not frozen:
        out.append(T("cli.sched.on_screen", shown=v["on_screen"], page=page or "—"))
    if now["keys_lent"]:
        out.append(T("cli.sched.sound", state=T("cli.sched.sound_on") if v["page_sound"]["active"] else T("cli.sched.sound_off")))
        out.append(T("cli.sched.keys", prev=v["keys"]["prev"], next=v["keys"]["next"]))
    elif not frozen:
        out.append(T("cli.sched.one_page"))
    if v["to_boundary_seconds"] is not None:
        out.append(T("cli.sched.boundary", when=_in(v["to_boundary_seconds"])))
    off = [p["app"] for p in v["pages"] if not p["live"]]
    if off:
        out.append(T("cli.sched.off", list=T("cli.list_sep").join(off)))
    return out


def lines_check(c):
    out = [c["message"]]
    if c.get("version"):
        out.append(T("cli.check.version", short=c["short"], subject=c["subject"] or T("cli.deploy.no_subject")))
    for n in c["nodes"]:
        mark = T("cli.check.fits") if n["fits"] else T("cli.check.no_fit")
        why = "" if n["fits"] else ": " + "; ".join(n["reasons"])
        use = T("cli.check.used_by", list=T("cli.list_sep").join(n["used_by"])) if n["used_by"] else ""
        state = link_label("online") if n["online"] else (link_label("sleeping") if n["sleepy"] else link_label("offline"))
        out.append(T("cli.check.dev_line", name=n["name"], kind=kind_label(n), state=state, mark=mark, why=why, use=use))
    for r in c["reasons"]:
        out.append(T("cli.check.blocked") + r)
    for x in c["conflicts"]:
        out.append(T("cli.check.claims") + x["text"])
    p = c["permissions"]
    if p:
        out.append(T("cli.check.perms", list=T("cli.list_sep").join(p["labels"][x] for x in p["uses"]) or T("cli.none"),
                     new=T("cli.check.perms_new", list=T("cli.list_sep").join(p["labels"][x] for x in p["new"])) if p["new"] else ""))
    sc = c["sim_check"]
    if sc.get("state") in ("ran", "cached"):
        out.append(T("cli.check.sim", when=T("cli.check.sim_cached") if sc["state"] == "cached" else T("cli.check.sim_ran"),
                     result=T("cli.check.sim_pass") if sc["ok"] else T("cli.check.sim_fail"), n=sc.get("pictures", 0),
                     boards=T("cli.list_sep").join(sc.get("boards", [])), sec=sc.get("seconds", 0),
                     why="" if sc["ok"] else "  -> " + "; ".join(sc.get("reasons", []) + sc.get("errors", []) + sc.get("rejected", []))))
        out.append(T("cli.check.sim_note"))
    elif sc.get("state") == "skipped":
        out.append(T("cli.check.sim_skipped", why=sc.get("why")))
    for w in c["warnings"]:
        out.append(T("cli.check.warning") + w)
    return out


def lines_nodes(nodes, now):
    out = []
    for n in nodes:
        st = link_label("online") if n["online"] else link_label(n["link"])
        wake = "" if not n["sleepy"] else T("cli.devices.deep_sleep", at=T("cli.devices.wake_at", time=_hhmm(n["next_wake_at"])) if n["next_wake_at"] and not n["online"] else "")
        out.append(T("cli.devices.line", name=n["name"], kind=kind_label(n), state=st, board=n["board"] or "—", wake=wake))
        for c in n["caps"]:
            out.append(T("cli.devices.cap", label=cap_label(c), id=c["id"], used=T("cli.devices.cap_used", app=c["used_by"]) if c["used_by"] else ""))
    return out or [T("cli.devices.none")]


def run(a, die, Report):
    from hub import msg
    msg.use(cli_lang())                           # sentences of errors raised in this process (a bad --slot, a locked state folder)
    words = list(a.words)
    sub = words[0] if words and words[0] in SUBCOMMANDS else None
    if sub is None and words:
        sub, words = "up", ["up"] + words
    if sub is None:
        return die(T("cli.deploy.what_now"), a.json, 2)
    sub = ALIASES.get(sub, sub)
    sub = ALIASES.get(sub, sub)
    rest = words[1:]
    rep = Report("deploy-" + sub, a.json)
    try:
        res = asyncio.run(_dispatch(a, sub, rest, rep))
    except RuntimeError as e:
        return die(str(e), a.json, 1)
    except Exception as e:  # noqa: BLE001
        from cli import hubfile
        if isinstance(e, hubfile.NoHub):
            return die(T("cli.deploy.no_hub", err=e), a.json, 1)
        if isinstance(e, ValueError):
            return die(str(e), a.json, 2)
        return die("%s: %s" % (type(e).__name__, e), a.json, 1)
    return res


def _need(rest, what):
    if not rest:
        raise ValueError(T("cli.deploy.missing", what=what))
    return rest[0]


def _kv(items):
    out = {}
    for it in items or []:
        if "=" not in it:
            raise ValueError(T("cli.deploy.bad_kv", item=it))
        k, v = it.split("=", 1)
        try:
            out[k] = json.loads(v)
        except ValueError:
            out[k] = v
    return out


def _confirm(a):
    out = []
    for x in a.confirm or []:
        out += [y for y in x.split(",") if y]
    return out


async def _schedule(a, rest, rep):
    from hub import schedule as S
    target = _need(rest, T("cli.deploy.need.screen"))
    node, _, cap = target.partition("/")
    cap = cap or "screen"
    if a.clear:
        r = await rpc(a, "schedule_clear", {"node": node, "cap": cap, **({"keep": a.keep} if a.keep else {})})
        return _show_reply(rep, r, time.time())
    if not a.slot:
        r = await rpc(a, "schedule_get", {"node": node, "cap": cap})
        if not r["schedules"]:
            rep.say(T("cli.deploy.no_schedule", node=node, cap=cap))
        for v in r["schedules"]:
            for l in lines_schedule(v):
                rep.say(l)
        rep.data.update(r)
        return rep.finish()
    args = {"node": node, "cap": cap, "slots": [S.parse_slot_spec(x) for x in a.slot]}
    if a.prev_key:
        args["prev_key"] = a.prev_key
    if a.next_key:
        args["next_key"] = a.next_key
    if a.page_sound:
        args["page_sound"] = a.page_sound == "on"
    if a.replace:
        args["replace"] = True
    if a.confirm:
        args["confirm"] = _confirm(a)
    r = await rpc(a, "schedule_set", args)
    rep.say(r["message"])
    if not r["ok"]:
        for x in r.get("reasons", []):
            if x != r["message"] and not r["message"].endswith(x):
                rep.say("  " + x)
        if r.get("code") == "conflict":
            rep.say(T("cli.deploy.add_replace"))
        if r.get("code") == "needs_confirm":
            rep.say(T("cli.deploy.add_confirm", list=",".join(r["needs_confirm"])))
    if r.get("schedule"):
        for l in lines_schedule(r["schedule"]):
            rep.say(l)
    rep.ok = r["ok"]
    rep.data.update(r)
    return rep.finish()


async def _dispatch(a, sub, rest, rep):
    now = time.time()
    if sub == "schedule":
        return await _schedule(a, rest, rep)
    if sub in ("up", "check"):
        app = _need(rest, T("cli.deploy.need.app"))
        args = {"app": app}
        if a.version:
            args["version"] = a.version
        if a.to:
            args["nodes"] = [x for t in a.to for x in t.split(",") if x]
        if a.recheck:
            args["recheck"] = True
        if sub == "check":
            if a.no_sim:
                args["sim"] = False
            r = await rpc(a, "check", args)
            for l in lines_check(r):
                rep.say(l)
            rep.ok = r["ok"]
            rep.data.update(r)
            return rep.finish()
        if a.replace:
            args["replace"] = True
        if a.confirm:
            args["confirm"] = _confirm(a)
        if a.set:
            args["settings"] = _kv(a.set)
        if a.wait is not None:
            args["wait"] = a.wait
        return _show_reply(rep, await rpc(a, "deploy", args), now)
    if sub == "rollback":
        args = {"app": _need(rest, T("cli.deploy.need.app"))}
        if a.version:
            args["to"] = a.version
        if a.replace:
            args["replace"] = True
        if a.wait is not None:
            args["wait"] = a.wait
        return _show_reply(rep, await rpc(a, "rollback", args), now)
    if sub == "remove":
        args = {"app": _need(rest, T("cli.deploy.need.app"))}
        if a.to:
            args["nodes"] = a.to
        if a.delete_data:
            args["data"] = True
        return _show_reply(rep, await rpc(a, "remove", args), now)
    if sub in ("stop", "retry"):
        args = {"app": _need(rest, T("cli.deploy.need.app"))}
        if sub == "retry" and a.wait is not None:
            args["wait"] = a.wait
        return _show_reply(rep, await rpc(a, sub, args), now)
    if sub == "set":
        app = _need(rest, T("cli.deploy.need.app"))
        args = {"app": app, "values": _kv(rest[1:]) if rest[1:] else {}, "reset": a.reset or []}
        if not args["values"] and not args["reset"]:
            raise ValueError(T("cli.deploy.what_set"))
        return _show_reply(rep, await rpc(a, "set_settings", args), now)
    if sub == "node-kind":
        if len(rest) < 2:
            raise ValueError(T("cli.deploy.usage_kind"))
        return _show_reply(rep, await rpc(a, "register_node", {"node": rest[0], "kind": rest[1]}), now)
    if sub == "status":
        args = {}
        if rest:
            args["app"] = rest[0]
        if a.readback:
            args["readback"] = True
        r = await rpc(a, "status", args)
        if not r["deployments"] and not r.get("available"):
            rep.say(T("cli.deploy.status_empty"))
        for d in r["deployments"]:
            for l in lines_deployment(d, r["now"]):
                rep.say(l)
        for v in r.get("available") or []:
            if v.get("version"):
                rep.say(T("cli.deploy.available", id=v["id"], version=v["version"], summary=v.get("summary") or ""))
            else:
                rep.say(T("cli.deploy.available_nocommit", id=v["id"], summary=v.get("summary") or ""))
        rep.data.update(r)
        return rep.finish()
    if sub == "nodes":
        r = await rpc(a, "nodes", {})
        for l in lines_nodes(r["nodes"], now):
            rep.say(l)
        rep.data.update(r)
        return rep.finish()
    if sub == "versions":
        args = {"app": _need(rest, T("cli.deploy.need.app"))}
        if a.limit:
            args["limit"] = a.limit
        r = await rpc(a, "versions", args)
        rep.say(r["message"] + (T("cli.deploy.dirty") if r.get("dirty") else ""))
        for v in r["versions"]:
            tag = T("cli.deploy.tag_live") if v.get("online") else T("cli.deploy.tag_before") if v.get("deployed_before") else ""
            rep.say("  %s　%s　%s%s" % (v["short"], time.strftime("%m-%d %H:%M", time.localtime(v["at"])), v["subject"], tag))
        rep.ok = r["ok"]
        rep.data.update(r)
        return rep.finish()
    raise ValueError(T("cli.deploy.unknown_sub", sub=sub))


def _show_reply(rep, r, now):
    rep.say(r["message"])
    if not r["ok"]:
        for x in r.get("reasons", []):
            if x != r["message"] and not r["message"].endswith(x):
                rep.say("  " + x)
        if r.get("code") == "conflict":
            rep.say(T("cli.deploy.add_replace"))
        if r.get("code") == "needs_confirm":
            rep.say(T("cli.deploy.add_confirm", list=",".join(r["needs_confirm"])))
        if r.get("check"):
            for l in lines_check(r["check"])[1:]:
                rep.say(l)
    if r.get("deployment"):
        for l in lines_deployment(r["deployment"], time.time()):
            rep.say(l)
    rep.ok = r["ok"]
    rep.data.update(r)
    return rep.finish()
