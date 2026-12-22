"""weave ui 的工作階段：沒有執行中的 Hub 就自己起一個（含預設的假板子和示範 app），有就接上去。
結束時只收掉自己起的東西。

hubfile 所有權（2026-12-12 開機競速事故的根因修法）：正式 Hub 的連線檔是它的財產——
工作台自建的 Hub 在正式檔被 claiming（mode=production，死活都不論）時改寫到旁邊的
自用檔，永遠不覆寫、不刪除正式檔；正式 Hub 就緒（檔案變成活的 production 宣告）時，
工作台收掉自建 Hub 改接正式的。規則不靠啟動先後或等待秒數：先後的任何組合都收斂到
「接上活著的正式 Hub」或「自己獨立跑」，不會互相覆寫。
"""
import asyncio
import os
import secrets
import signal
from pathlib import Path

from cli import hubfile
from cli.lang import T
from cli.demo import HOST, STANDARD
from hub.control import HubControl
from hub.hub import Hub
import plugins
from hub.trace import Trace
from plugins import offers, sources as plugin_sources
from workbench import server
from workbench.core import Workbench

ROOT = Path(__file__).resolve().parent.parent
TRACE_KEEP = 20000
ADOPT_POLL = 0.5                 # how often an own-Hub workbench re-checks whether the production Hub has claimed its file (state check, not a startup delay: correctness never depends on it)
DEMO_VALUES = {("epaper", "temp"): 23.5, ("epaper", "humidity"): 61.0}      # 和 demo 劇本一樣的起始值


def _own_hubfile_path(hub_file, production_claimed):
    """Where our own Hub may write: the given path normally, but next to it when that path is
    claimed by a production Hub (alive or momentarily down) — that file is not ours to overwrite."""
    return str(hub_file) + ".ui" if production_claimed else str(hub_file)


async def _watch_production(hub_file, own_info, adopted):
    """Set `adopted` once the file at hub_file describes a live production Hub that is not ours."""
    while True:
        await asyncio.sleep(ADOPT_POLL)
        raw = hubfile.read_raw(hub_file)
        if hubfile.is_production(raw) and hubfile.alive(raw) \
                and (raw.get("pid"), raw.get("port")) != (own_info["pid"], own_info["port"]):
            adopted.set()
            return


def is_loopback(host):
    return host in ("127.0.0.1", "localhost", "::1")


async def run(host="127.0.0.1", port=0, hub_file=hubfile.DEFAULT, apps=("comfort",), watch=True, seed=True,
              defaults=True, allow_hosts=(), say=print, ready=None, stop_event=None, vibe=True, vibe_engine=None, front=None):
    """ready(url, info)：伺服器起來後呼叫（測試用）。stop_event：外面可以叫它結束。
    vibe：掛上「說一句話做出功能」（vibe/）；vibe_engine：測試可以放自己的引擎（假 agent）。
    front: see workbench/httpd.py; for a program that embeds the workbench. What such a program offers is set in plugins/offers.py before this is called."""
    if vibe:
        offers.need("agent")
    if vibe and vibe_engine is None:
        from vibe import agent as vibe_agent, config as vibe_config
        lost = [c for c, found in vibe_agent.preflight(vibe_config.load()) if not found]
        if lost:
            raise RuntimeError(T("cli.ui.vibe_agent_missing", cmds=", ".join(lost)))
    stop = stop_event or asyncio.Event()
    while True:                                     # one iteration per backend generation (own, then attached after adoption)
        hub = control = trace = None
        wrote_hubfile = None
        own_info = None
        wb = srv = engine = None
        watcher = None
        adopted = asyncio.Event()
        loop = asyncio.get_running_loop()
        signals = []
        try:
            try:
                info = hubfile.read(hub_file)
                mode = "attached"
                say(T("cli.ui.attached", host=info["host"], port=info["port"]))
            except hubfile.NoHub:
                claimed = hubfile.is_production(hubfile.read_raw(hub_file))
                own_path = _own_hubfile_path(hub_file, claimed)
                token = secrets.token_hex(16)
                trace_path = Path(hub_file).with_name("ui-trace.jsonl")      # 預設就是 out/ui-trace.jsonl
                trace_path.parent.mkdir(parents=True, exist_ok=True)
                trace = Trace(str(trace_path), max_events=TRACE_KEEP)
                hub = Hub(token, trace=trace)
                await hub.start()
                try:
                    plugins.ensure_workspace()            # the workspace exists before the app list is read, so apps vibe makes later are found
                except (OSError, plugins.PluginError):
                    pass                                  # no usable workspace: the examples are still listed
                control = HubControl(hub, plugin_sources.app_sources(), watch=watch)
                info = {"host": "127.0.0.1", "port": hub.port, "token": token, "pid": os.getpid(), "platform": hub.platform}
                hubfile.write(info, own_path)
                wrote_hubfile, own_info = own_path, info
                mode = "own"
                say(T("cli.ui.own_hub", port=hub.port))

            wb = Workbench(info, plugin_sources.board_dirs(), mode)
            if mode == "attached":
                wb.reload_info = lambda: hubfile.read(hub_file)      # after the Hub restarts it writes a new token (and maybe port) here
            await wb.start()
            if mode == "own" and defaults:
                for board, name in list(STANDARD) + [HOST]:
                    await wb.add_sim(board, name)
                if seed:
                    await wb.seed_values(DEMO_VALUES)
                for a in apps:
                    try:
                        await wb.app_action(a, "start")
                    except Exception as e:  # noqa: BLE001
                        say(T("cli.ui.app_failed", app=a, err=e))
            srv = server.build(wb, host, port, allow_hosts, front)
            if vibe:
                from vibe import web as vibe_web
                from vibe.engine import Engine
                try:
                    engine = vibe_engine or Engine(plugins.ensure_workspace(), code_root=ROOT)
                except (OSError, plugins.PluginError) as e:      # no usable workspace: the workbench still runs, only "say one sentence" is off
                    say(T("cli.ui.no_workspace", err=e))
                    engine = None
                if engine is not None:
                    vibe_web.mount(srv, engine)
            await srv.start()
            shown = host if ":" not in host else "[%s]" % host
            url = "http://%s:%d/" % (shown, srv.port)
            say(T("cli.ui.url") + url)
            if not is_loopback(host):
                say(T("cli.ui.no_login"))
            say(T("cli.ui.bye"))
            if ready:
                ready(url, info)
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, stop.set)
                    signals.append(sig)
                except (NotImplementedError, RuntimeError):
                    pass
            waiters = {asyncio.create_task(stop.wait())}
            if mode == "own":
                watcher = asyncio.create_task(_watch_production(hub_file, own_info, adopted))
                waiters.add(asyncio.create_task(adopted.wait()))
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            for w in waiters:
                w.cancel()
        finally:
            for sig in signals:
                try:
                    loop.remove_signal_handler(sig)
                except (NotImplementedError, RuntimeError):
                    pass
            if watcher is not None:
                watcher.cancel()
            if engine is not None:
                await engine.close()
            if srv is not None:
                await srv.stop()
            if wb is not None:
                await wb.stop()
            if control is not None:
                await control.shutdown()
            if hub is not None:
                await hub.stop()
            if trace is not None:
                trace.close()
            if wrote_hubfile is not None and own_info is not None:
                hubfile.remove_if(wrote_hubfile, own_info["pid"], own_info["port"])   # only ever our own file
        if not adopted.is_set() or stop.is_set():
            break
    return 0
