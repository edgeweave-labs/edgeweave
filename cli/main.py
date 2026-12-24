"""bin/weave：唯一的操作入口（人和 agent 都用它）。輸出預設簡短，完整內容在 out/logs/；--json 給 agent。"""
import argparse
import asyncio
import json
import os
import secrets
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import plugins  # noqa: E402
from plugins import sources as plugin_sources  # noqa: E402
from cli import command, describe, doctor, hubfile, hubowner, scaffold, shot  # noqa: E402
from i18n import cli_lang  # noqa: E402
from cli.lang import T  # noqa: E402
from cli.report import Report, die  # noqa: E402
from cli.tool import ensure_built, find, run_node, with_tool  # noqa: E402


def parser(argv=()):
    ap = argparse.ArgumentParser(prog="weave", description=T("cli.help.weave"))
    ap.add_argument("--json", action="store_true", help=T("cli.help.json"))
    ap.add_argument("--hub-file", default=None, help=T("cli.help.hub_file_default"))   # None keeps "did the user name one" separate from the value (cli/hubfile.named)
    common = argparse.ArgumentParser(add_help=False)          # 讓 --json 放在子指令後面也行
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=T("cli.help.json"))
    common.add_argument("--hub-file", default=argparse.SUPPRESS, help=T("cli.help.hub_file"))
    ap.add_argument("--version", action="store_true", dest="show_version", help=T("cli.help.version"))
    sub = ap.add_subparsers(dest="cmd", required=False)       # main() asks for it: `weave --version` has none
    _orig = sub.add_parser
    sub.add_parser = lambda *a, **k: _orig(*a, parents=[common], **k)

    sub.add_parser("pool", help=T("cli.help.pool"))

    p = sub.add_parser("hub", help=T("cli.help.hub"))
    p.add_argument("--app", action="append", default=[], metavar=T("cli.meta.dir"))
    p.add_argument("--trace", default="out/trace.jsonl")
    p.add_argument("--port", type=int, default=0, help=T("cli.help.port_auto"))
    p.add_argument("--listen-lan", metavar=T("cli.meta.addr_port"), default=None, help=T("cli.help.hub.listen_lan"))
    p.add_argument("--secrets", metavar=T("cli.meta.file"), default=None, help=T("cli.help.hub.secrets"))
    p.add_argument("--production", action="store_true", help=T("cli.help.hub.production"))
    p.add_argument("--state-dir", default=None, metavar=T("cli.meta.dir"), help=T("cli.help.hub.state_dir"))
    p.add_argument("--workspace", default=None, metavar=T("cli.meta.dir"), help=T("cli.help.hub.workspace"))

    p = sub.add_parser("service", help=T("cli.help.service"))
    p.add_argument("board", help=T("cli.help.sim.board"))
    p.add_argument("--name", help=T("cli.help.sim.name"))
    p.add_argument("--sandbox", action="store_true", help=T("cli.help.sim.sandbox"))
    p.add_argument("--fixture", action="append", default=[], metavar=T("cli.meta.kind_file"), help=T("cli.help.sim.fixture"))

    p = sub.add_parser("app", help=T("cli.help.app"))
    asub = p.add_subparsers(dest="app_cmd", required=True)
    asub.add_parser = lambda *a, **k: argparse._SubParsersAction.add_parser(asub, *a, parents=[common], **k)
    r = asub.add_parser("run", help=T("cli.help.app.run"))
    r.add_argument("dir")
    r.add_argument("--trace", default="out/trace.jsonl")
    n = asub.add_parser("new", help=T("cli.help.app.new"))
    n.add_argument("name")
    n.add_argument("--dry-run", action="store_true")
    k = asub.add_parser("pack", help=T("cli.help.app.pack"))
    k.add_argument("app", help=T("cli.help.app.pack.app"))
    k.add_argument("--to", required=True, metavar=T("cli.meta.dir"), help=T("cli.help.app.pack.to"))
    k.add_argument("--rev", default=None, help=T("cli.help.app.pack.rev"))
    for verb in ("install", "remove", "rollback"):
        v = asub.add_parser(verb, help=T("cli.help.app." + verb))
        v.add_argument("app", help=T("cli.help.app.device.app"))
        v.add_argument("--device", required=True, help=T("cli.help.app.device.device"))
        if verb == "install":
            v.add_argument("--version", default=None, help=T("cli.help.app.install.version"))
            v.add_argument("--target", choices=("sd", "internal"), default="sd", help=T("cli.help.app.install.target"))
            v.add_argument("--perm", action="append", default=[], metavar="CLASS=auto|ask|deny", help=T("cli.help.app.install.perm"))
            v.add_argument("--confirm", action="append", default=[], metavar="CLASS", help=T("cli.help.app.install.confirm"))
    o = asub.add_parser("on", help=T("cli.help.app.on"))
    o.add_argument("--device", required=True, help=T("cli.help.app.device.device"))
    t = asub.add_parser("test", help=T("cli.help.app.test"))
    t.add_argument("app", help=T("cli.help.app.test.app"))
    t.add_argument("unittest_args", nargs=argparse.REMAINDER, help=T("cli.help.app.test.rest"))

    p = sub.add_parser("config", help=T("cli.help.config"))
    csub = p.add_subparsers(dest="config_cmd")
    csub.add_parser = lambda *a, **k: argparse._SubParsersAction.add_parser(csub, *a, parents=[common], **k)
    c = csub.add_parser("set", help=T("cli.help.config.set"))
    c.add_argument("key")
    c.add_argument("values", nargs="+")
    c = csub.add_parser("unset", help=T("cli.help.config.unset"))
    c.add_argument("key")

    p = sub.add_parser("shot", help=T("cli.help.shot"))
    p.add_argument("node", metavar="device")
    p.add_argument("-o", "--output", default=None)
    p.add_argument("--cap", default=None, help=T("cli.help.shot.cap"))

    p = sub.add_parser("ui", help=T("cli.help.ui"))
    p.add_argument("--host", default="127.0.0.1", help=T("cli.help.ui.host"))
    p.add_argument("--port", type=int, default=0, help=T("cli.help.port_auto"))
    p.add_argument("--allow-host", action="append", default=[], metavar=T("cli.meta.name"), help=T("cli.help.ui.allow_host"))
    p.add_argument("--state-dir", default=None, metavar=T("cli.meta.dir"), help=T("cli.help.ui.state_dir"))
    p.add_argument("--no-vibe", action="store_true", help=T("cli.help.ui.no_vibe"))

    sub.add_parser("doctor", help=T("cli.help.doctor"))
    sub.add_parser("plugins", help=T("cli.help.plugins"))
    p = sub.add_parser("ble-bridge", help=T("cli.help.ble"))
    p.add_argument("device", nargs="?", default=None, help=T("cli.help.ble.device"))
    p.add_argument("--scan-seconds", type=int, default=30, help=T("cli.help.ble.scan"))
    p.add_argument("--forever", action="store_true", help=T("cli.help.ble.forever"))
    p.add_argument("--hub-addr", default=None, metavar="HOST:PORT", help=T("cli.help.ble.hub_addr"))
    p.add_argument("--write-mode", choices=("request", "command"), default="request", help=T("cli.help.ble.write_mode"))
    from vibe import cli as vibe_cli
    vibe_cli.add_parser(sub, common)
    from cli import device as _device
    _device.add_parser(sub)                  # weave device build／doctor／ports／backup／flash／restore
    from cli import mydevices as _mydevices
    _mydevices.extend(sub.choices["device"])     # weave device list／show／rename／remove／restore（我的裝置，cli/mydevices.py）
    from cli import deploy as _deploy
    _deploy.add_parser(sub)                  # weave deploy：小專案上線到正式場
    from cli import launch as _launch
    _launch.add_parser(sub)                  # weave launch：啟動器型裝置的 app 管理（cli/launch.py）
    from cli import boards as _boards
    _boards.add_parser(sub)                  # weave board list／validate／import／verify：型號庫（板子設定檔）
    from cli import fetch as _fetch
    _fetch.add_parser(sub)                   # weave fetch: fetch a web picture into <app>/assets/
    from cli import icon as _icon
    _icon.add_parser(sub)                    # weave icon：真圖縮成 16x16 1-bit hex
    from cli import image as _image
    _image.add_parser(sub)                   # weave image：照片轉成螢幕的 image 元素（縮放、裁切、實拍色抖動）
    from cli import show as _show
    _show.add_parser(sub)                    # weave show：場景檔送上裝置螢幕；只收 image 的螢幕由主機算圖（hub/hostrender.py）
    a_plugin_commands.clear()
    a_plugin_commands.update(command.add_parsers(sub, argv))      # what the plugins add (cli/command.py)
    return ap


# ---------------------------------------------------------------- 各指令

def cmd_doctor(a):
    rep = Report("doctor", a.json)
    items = doctor.checks()
    label = {"ok": T("cli.doctor.ok"), "warn": T("cli.doctor.warn"), "missing": T("cli.doctor.missing"),
             "optional": T("cli.doctor.optional")}
    for name, st, text, fix in items:
        line = "%s %s: %s" % (label[st], name, text)
        if st != "ok" and fix:
            line += "  → " + fix
        rep.say(line)
        if st == "missing":
            rep.ok = False
    rep.data["checks"] = [{"name": n, "status": s, "detail": t, "fix": f} for n, s, t, f in items]
    rep.say(T("cli.doctor.all_good") if rep.ok else T("cli.doctor.has_gaps"))
    return rep.finish()


def cmd_plugins(a):
    import plugins
    from plugins import extensions, sources
    rep = Report("plugins", a.json)
    try:
        d = plugins.discover()
    except plugins.PluginError as e:
        return die(str(e), a.json, 1)
    for p in d.loaded:
        sep = T("cli.list_sep")
        rep.say(T("cli.plugins.loaded", id=p.id, version=p.version, root=p.root, caps=sep.join(sorted(p.fragment["capabilities"])) or T("cli.none"), boards=sep.join(p.board_ids()) or T("cli.none")))
    for r in d.rejected:
        rep.say(T("cli.plugins.rejected", id=r["id"] or "?", path=r["path"], reason=r["reason"]))
    if not d.loaded and not d.rejected:
        rep.say(T("cli.plugins.none_set"))
    srcs = sources.app_sources()
    for s in srcs:
        if s.origin == "builtin":
            rep.say(T("cli.plugins.app_source", label=T("cli.source." + s.kind), dir=s.dir, n=len(s.app_dirs())))
        else:                                                   # a plugin's: its own name, and its place when it has a folder
            try:
                n = len(s.list_apps())
            except Exception as e:  # noqa: BLE001 - a plugin's code: one that fails must not hide the others
                rep.say(T("cli.plugins.source_failed", label=s.label, plugin=s.origin.split(":", 1)[1], reason="%s: %s" % (type(e).__name__, e)))
                continue
            rep.say(T("cli.plugins.plugin_source", label=s.label, plugin=s.origin.split(":", 1)[1], n=n))
    for plugin_id, reason in extensions.errors().items():
        rep.say(T("cli.plugins.extensions_not_loaded", plugin=plugin_id, reason=reason))
    rep.data.update(loaded=[p.describe() for p in d.loaded], rejected=d.rejected,
                    app_sources=[dict(s.describe(), origin=s.origin, dir=str(s.dir) if s.dir else None) for s in srcs],
                    extension_errors=extensions.errors())
    return rep.finish()


def _named_anew(key):
    """The owner wrote `owner_apps`: the Live Hub takes the devices with these names as they are now (hub/ownerdevices.py)."""
    if key == "owner_apps":
        from hub import ownerdevices
        from hub.deploystate import default_state_dir
        ownerdevices.forget(default_state_dir())


def cmd_config(a):
    rep = Report("config", a.json)
    cmd = getattr(a, "config_cmd", None)
    try:
        if cmd == "set":
            path = plugins.set_setting(a.key, a.values)
            _named_anew(a.key)
            rep.say(T("cli.config.written", path=path, setting=a.key))
        elif cmd == "unset":
            had = plugins.unset_setting(a.key)
            _named_anew(a.key)
            rep.say(T("cli.config.removed", path=plugins.config_path(), setting=a.key) if had else T("cli.config.not_there", setting=a.key, path=plugins.config_path()))
        rep.say(T("cli.config.file", path=plugins.config_path(), note="" if plugins.config_path().exists() else T("cli.config.file_missing")))
        rows, problems = plugins.effective_settings(), plugins.setting_problems()
    except plugins.PluginError as e:
        return die(str(e), a.json, 2)
    for r in rows:
        value = T("cli.list_sep").join(r["value"]) or T("cli.config.empty") if isinstance(r["value"], list) else r["value"]
        rep.say("%-12s %s    %s" % (r["key"], value, T("cli.config.source", source=r["source"])))
    for problem in problems:
        rep.say(T("cli.config.problem", problem=problem, path=plugins.config_path()))
    rep.data.update(config_file=str(plugins.config_path()), settings=rows, problems=problems)
    return rep.finish()


def cmd_app_test(a):
    from cli import app_test
    return app_test.run(a, die, Report)


def cmd_app_device(a):
    from cli import appdevice
    return appdevice.run(a, die, Report)


def cmd_app_pack(a):
    """weave app pack <app> --to <storage root>: write the package of an app (its files and app.cbor) to <root>/apps/<id>/, the folder the device reads."""
    from plugins import sources
    from hub import apppack
    d = sources.resolve_app(a.app)
    if d is None:
        return die(T("cli.apptest.not_found", app=a.app), a.json, 2)
    rev = a.rev
    if rev is None:
        r = subprocess.run(["git", "-C", str(d), "rev-parse", "HEAD"], capture_output=True, text=True)
        rev = r.stdout.strip() if r.returncode == 0 else ""
    dest = Path(a.to).expanduser() / "apps" / d.name
    try:
        names = apppack.write(d, dest, rev)
    except apppack.PackError as e:
        return die(str(e), a.json, 2)
    rep = Report("app-pack", a.json)
    rep.say(T("cli.pack.done", app=d.name, dest=dest, files=len(names)))
    rep.data.update(app=d.name, dest=str(dest), files=names, rev=rev)
    return rep.finish()


def cmd_app_new(a):
    try:
        d, files = scaffold.create(a.name, dry_run=a.dry_run)
    except ValueError as e:
        return die(str(e), a.json, 2)
    rep = Report("app-new", a.json)
    rel = str(d)
    rep.say(T("cli.appnew.dry" if a.dry_run else "cli.appnew.created") + rel + T("cli.appnew.tail", files=T("cli.list_sep").join(files)))
    if not a.dry_run:
        rep.say(T("cli.appnew.repo"))
        rep.say(T("cli.appnew.next", rel=rel))
    rep.data.update(dir=rel, files=files, dry_run=a.dry_run)
    return rep.finish()


async def _hub_main(apps, trace_path, port, as_json):
    from hub.apphost import AppError, AppHost
    from hub.hub import Hub
    from hub.trace import Trace
    hubowner.check(a_hubfile[0])
    token = secrets.token_hex(16)
    trace = Trace(trace_path)
    lan_kw = {}
    if a_lan["listen"]:                           # 區網監聽（預設關）：docs/reference/auth.md
        from hub import auth as hub_auth
        host, _, lport = a_lan["listen"].rpartition(":")
        hub_auth.check_listen(host, {"x": b""})          # 先擋「所有介面」，再讀 secrets 檔
        keys = hub_auth.keys_from_env(hub_auth.load_env(a_lan["secrets"]))
        lan_kw = {"keys": keys, "lan_listen": (host, int(lport or 0))}
    from hub.nightwash import NightWash
    hub = Hub(token, trace=trace, port=port, night_wash=NightWash.from_env(), **lan_kw)      # 每天夜間對支援局部刷新的螢幕洗白一次（hub/nightwash.py）
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)          # before anybody can know that the Hub is there
    await hub.start()
    if hub.lan_port:
        print(T("cli.hub.lan", host=hub.lan[0], port=hub.lan_port), flush=True)
    from hub.control import HubControl            # 讓 weave ui（工作台）接上來之後也能管這些 app
    control = HubControl(hub, plugin_sources.app_sources())
    info = {"host": "127.0.0.1", "port": hub.port, "token": token, "pid": os.getpid(), "platform": hub.platform, "plugins": plugins.loaded_ids()}
    if hub.lan_port:
        info.update(lan_host=hub.lan[0], lan_port=hub.lan_port)   # ble-bridge 要接這個（實體節點走 HMAC，不收 token）
    hubowner.claim(info, a_hubfile[0])
    hosts = []
    try:
        print(T("cli.hub.running", port=hub.port, hubfile=a_hubfile[0], trace=trace_path), flush=True)
        print(T("cli.hub.next"), flush=True)
        for d in apps:
            try:
                host = AppHost(hub, d)
            except AppError as e:
                print(T("cli.hub.app_fail", dir=d, err=e), flush=True)
                return 2
            host.start_when_ready()
            control.adopt(host.spec["id"], host)
            hosts.append(host)
            print(T("cli.hub.app_loaded", id=host.spec["id"]), flush=True)
            for name, kind in missing_needs(hub, host.spec):
                print(T("cli.hub.waiting_caps", id=host.spec["id"], list="%s (%s)" % (name, kind)), flush=True)
        await stop.wait()
    finally:
        from hub import service as hub_service
        with hub_service.still_writing(lambda: hub_service.in_words([hub.storage.waiting(), trace.waiting()])):
            await control.shutdown()
            for h in hosts:
                await h.stop()
            await hub.stop()
            trace.close()
            hubowner.withdraw(info, a_hubfile[0])   # never delete a file another owner has since written
    return 0


a_hubfile = [hubfile.DEFAULT]
a_plugin_commands = {}
a_lan = {"listen": None, "secrets": None}


def missing_needs(hub, spec):
    """[(need name, kind)] of the required needs with no capability in the pool right now (optional ones are skipped)."""
    out = []
    for name, n in spec.get("needs", {}).items():
        if n.get("optional"):
            continue
        try:
            found = hub.directory.query(n["kind"], n.get("where") or {})
        except ValueError:
            found = []
        if not found:
            out.append((name, n["kind"]))
    return out


def cmd_hub(a, apps=None, trace=None):
    from hub.appspec import AppError, load_app
    from plugins import sources
    wanted = apps if apps is not None else a.app
    dirs = []
    for w in wanted:
        d = sources.resolve_app(w)
        if d is None:
            return die(T("cli.apptest.not_found", app=w), a.json, 2)
        try:
            load_app(d)
        except AppError as e:
            return die(T("cli.hub.app_fail", dir=d, err=e), a.json, 2)
        dirs.append(d)
    apps = dirs
    ensure_built("build/libweave_scene.so", "build/weave-rt")
    if getattr(a, "production", False):
        from cli import deploy as _deploy
        return _deploy.serve(a, die)
    a_lan.update(listen=getattr(a, "listen_lan", None), secrets=getattr(a, "secrets", None))
    try:
        return asyncio.run(_hub_main(apps, trace or a.trace, a.port if hasattr(a, "port") else 0, a.json))
    except (ValueError, ConnectionError) as e:        # 區網監聽的條件不合（位址、金鑰、secrets 檔）：講清楚，不丟 traceback
        return die(str(e), a.json, 1)


def cmd_app_run(a):
    return cmd_hub(a, apps=[a.dir], trace=a.trace)


def cmd_service(a):
    """weave service MODEL: a service node of this computer (a model with chip = "host"), in the foreground."""
    from hostnode.node import HostNode
    from plugins.library import load_board
    try:
        board = load_board(a.board)
    except (FileNotFoundError, ValueError) as e:
        return die(str(e), a.json, 2)
    if board.get("chip") != "host":
        return die(T("cli.service.not_a_service", id=board["id"]), a.json, 2)
    return run_node(a, HostNode)


def cmd_pool(a):
    rep = Report("pool", a.json)

    async def fn(c):
        return c.directory
    try:
        d = asyncio.run(with_tool(a, fn))
    except hubfile.NoHub as e:
        return die(str(e), a.json, 1)
    lines = describe.pool_lines(d)
    rep.say(lines[0])
    for l in lines[1:]:
        rep.say(l) if len(lines) <= 30 else rep.detail(l)
    if len(lines) > 30:
        rep.say(T("cli.pool.too_long"))
    rep.data["directory"] = d
    return rep.finish()


def cmd_shot(a):
    rep = Report("shot", a.json)

    async def fn(c):
        n = find(c, a.node)
        scr = shot.screens(n, a.cap)
        if not scr:
            raise LookupError(T("cli.shot.no_screen", name=n["name"], cap=T("cli.shot.id_cap", cap=a.cap) if a.cap else ""))
        if len(scr) > 1:
            raise LookupError(T("cli.shot.several", name=n["name"], ids=T("cli.list_sep").join(x["id"] for x in scr)))
        return n, await shot.read_back(c, n, scr[0]["id"])
    try:
        n, s = asyncio.run(with_tool(a, fn))
    except (hubfile.NoHub, LookupError) as e:
        return die(str(e), a.json, 1)
    except Exception as e:  # noqa: BLE001
        return die("%s: %s" % (type(e).__name__, e), a.json, 1)
    out = a.output or str(ROOT / "out" / ("%s.png" % n["name"]))
    ident = shot.save(s, n, out)
    if not ident["same_device"]:
        rep.fail(T("cli.shot.identity"))
    if not ident["sha256_verified"]:
        rep.fail(T("cli.shot.hash"))
    rep.say(T("cli.shot.saved", out=out, w=s["width"], h=s["height"]))
    rep.say(T("cli.shot.evidence", name=n["name"], nid=ident["node_id"], boot=s["boot_id"], sha=s["sha256"][:16]))
    rep.data.update(ident)
    return rep.finish()


def cmd_ui(a):
    ensure_built("build/libweave_scene.so", "build/weave-rt")
    from workbench import session
    return asyncio.run(session.run(host=a.host, port=a.port, hub_file=hubfile.named(a) or hubfile.DEFAULT, allow_hosts=a.allow_host, vibe=not a.no_vibe,
                                   state_dir=a.state_dir, say=lambda m: print(m, flush=True)))


def cmd_ble_bridge(a):
    from link import ble_bridge
    args = ([a.device] if a.device else []) + ["--scan-seconds", str(a.scan_seconds)] + (["--forever"] if a.forever else [])
    if a.hub_addr:
        args += ["--hub-addr", a.hub_addr]
    args += ["--write-mode", a.write_mode]
    # Every command uses the one rule (cli/hubfile.resolve): an unnamed bridge follows the Live Hub too.
    args += ["--hub-file", str(hubfile.resolve(a))]
    return ble_bridge.main(args)


def cmd_vibe(a):
    from vibe import cli as vibe_cli
    return vibe_cli.run(a)


def cmd_version(a):
    from hub import platformid
    p = platformid.identity()
    if a.json:
        print(json.dumps(p, ensure_ascii=False, indent=2))
    else:
        print("\n".join(doctor.platform_lines(p)))
    return 0


def main(argv=None):
    from hub import msg
    token = msg.use(cli_lang())                   # sentences of errors raised in this process (a missing secrets file, a bad app.toml)
    try:
        return _main(argv)
    finally:
        msg.reset(token)


def _main(argv):
    argv = sys.argv[1:] if argv is None else argv
    ap = parser(argv)
    a = ap.parse_args(argv)
    if a.show_version:
        return cmd_version(a)
    if a.cmd is None:
        ap.error("the following arguments are required: cmd")
    a_hubfile[0] = str(hubfile.named(a) or hubfile.DEFAULT)   # a Hub that starts writes its own file: the named one, else the foreground default
    try:
        if a.cmd == "device":
            from cli import mydevices
            if a.dev_cmd in mydevices.VERBS:
                return mydevices.run(a, die, Report)
            from cli import device
            return device.run(a)
        if a.cmd == "board":
            from cli import boards as _boards
            return _boards.run(a)
        if a.cmd == "icon":
            from cli import icon as _icon
            return _icon.run(a)
        if a.cmd == "image":
            from cli import image as _image
            return _image.run(a, die, Report)
        if a.cmd == "show":
            from cli import show as _show
            return _show.run(a, die, Report)
        if a.cmd == "fetch":
            from cli import fetch as _fetch
            return _fetch.run(a)
        if a.cmd == "deploy":
            from cli import deploy as _deploy
            return _deploy.run(a, die, Report)
        if a.cmd == "launch":
            from cli import launch as _launch
            return _launch.run(a, die, Report)
        if a.cmd == "app":
            return {"run": cmd_app_run, "new": cmd_app_new, "test": cmd_app_test, "pack": cmd_app_pack,
                    "install": cmd_app_device, "remove": cmd_app_device, "rollback": cmd_app_device, "on": cmd_app_device}[a.app_cmd](a)
        if a.cmd in a_plugin_commands:
            return a_plugin_commands[a.cmd].run(a)
        return {"pool": cmd_pool, "hub": cmd_hub, "service": cmd_service, "shot": cmd_shot, "doctor": cmd_doctor, "ui": cmd_ui, "vibe": cmd_vibe,
                "ble-bridge": cmd_ble_bridge, "plugins": cmd_plugins, "config": cmd_config}[a.cmd](a)
    except KeyboardInterrupt:
        return 130
