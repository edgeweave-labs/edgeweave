"""weave ui 的工作階段：有執行中的 Hub 就接上去；沒有就在行程內起同一套 live Hub（hub/stack.py，自己的狀態資料夾）。

結束時只收掉自己起的東西。

hubfile 所有權（2026-12-12 開機競速事故的根因修法）：正式 Hub 的連線檔是它的財產——
工作台自建的 Hub 在正式檔被 claiming（mode=production，死活都不論）時改寫到旁邊的
自用檔，永不覆寫、不刪除正式檔；正式 Hub 就緒（檔案變成活的 production 宣告）時，
工作台收掉自建 Hub 改接正式的。規則不靠啟動先後或等待秒數：先後的任何組合都收斂到
「接上活著的正式 Hub」或「自己獨立跑」，不會互相覆寫。
"""
import asyncio
import contextlib
import os
import signal
from pathlib import Path

from cli import hubfile
from cli.lang import T
from hub.stack import Interrupted, Stack
import plugins
from plugins import offers, sources as plugin_sources
from workbench import server
from workbench.core import Workbench

ROOT = Path(__file__).resolve().parent.parent
ADOPT_POLL = 0.5                 # how often an own-Hub workbench re-checks whether the production Hub has claimed its file (state check, not a startup delay: correctness never depends on it)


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


@contextlib.contextmanager
def _signals(stop):
    """SIGINT and SIGTERM set `stop`, from before anything is started until everything has ended: one that comes early is not lost, one that comes again does not cut off a Hub that is writing.
    Where the loop cannot have them (not the main thread) they stay as they are."""
    loop, ours = asyncio.get_running_loop(), []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
            ours.append(sig)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        yield
    finally:
        for sig in ours:
            loop.remove_signal_handler(sig)


def _live_state_dir():
    """The folder a Live Hub keeps its state in (the default state folder, honoring the environment)."""
    from hub.deploystate import default_state_dir
    return default_state_dir()


async def run(host="127.0.0.1", port=0, hub_file=hubfile.DEFAULT, allow_hosts=(), say=print, ready=None, stop_event=None, vibe=True, vibe_engine=None,
              front=None, state_dir=None):
    """ready(url, info)：伺服器起來後呼叫（測試用）。stop_event：外面可以叫它結束。
    state_dir：自己起 Hub 時的狀態資料夾（預設是連線資訊檔旁邊的 ui-state）。
    vibe：掛上「說一句話做出功能」（vibe/）；vibe_engine：測試可以放自己的引擎（假 agent）。
    front: see workbench/httpd.py; for a program that embeds the workbench. What such a program offers is set in plugins/offers.py before this is called."""
    if state_dir is not None and Path(state_dir).expanduser().resolve() == _live_state_dir().resolve():
        # The Live Hub's own state folder: our own Hub must not live in it. Say so instead of
        # quietly using another folder (to use the Live Hub, start it first and connect with --hub-file).
        say(T("cli.ui.state_dir_is_live", path=state_dir))
        return 2
    if vibe:
        offers.need("agent")
    if vibe and vibe_engine is None:
        from vibe import agent as vibe_agent, config as vibe_config
        lost = [c for c, found in vibe_agent.preflight(vibe_config.load()) if not found]
        if lost:
            # No agent on this computer: "say one sentence" is simply off, the workbench still opens.
            say(T("cli.ui.no_vibe_agent", cmds=", ".join(lost)))
            vibe = False
    stop = stop_event or asyncio.Event()
    with _signals(stop):
        return await _run(stop, host, port, hub_file, allow_hosts, say, ready, vibe, vibe_engine, front, state_dir)


async def _run(stop, host, port, hub_file, allow_hosts, say, ready, vibe, vibe_engine, front, state_dir):
    while True:                                     # one iteration per backend generation (own, then attached after adoption)
        stack = None
        wrote_hubfile = None
        own_info = None
        wb = srv = engine = None
        watcher = None
        adopted = asyncio.Event()
        try:
            try:
                info = hubfile.read(hub_file)
                mode = "attached"
                say(T("cli.ui.attached", host=info["host"], port=info["port"], path=hub_file))
            except hubfile.NoHub:
                claimed = hubfile.is_production(hubfile.read_raw(hub_file))
                own_path = _own_hubfile_path(hub_file, claimed)
                try:
                    plugins.ensure_workspace()            # the workspace exists before the app list is read, so apps vibe makes later are found
                except (OSError, plugins.PluginError):
                    pass                                  # no usable workspace: the examples are still listed
                starting = Stack(state_dir or Path(str(hub_file)).with_name("ui-state"), stop=stop)
                try:
                    stack = await starting.start()
                except Interrupted:
                    break
                info = {**stack.info, "pid": os.getpid(), "mode": "ui"}      # not "production": that claim is the live Hub's (above)
                hubfile.write(info, own_path)
                wrote_hubfile, own_info = own_path, info
                mode = "own"
                say(T("cli.ui.own_hub", port=stack.hub.port))

            wb = Workbench(info, plugin_sources.board_dirs(), mode)
            if mode == "attached":
                wb.reload_info = lambda: hubfile.read(hub_file)      # after the Hub restarts it writes a new token (and maybe port) here
            await wb.start()
            engine = None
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
                    if vibe_engine is None:
                        from vibe.engine import HubLink
                        engine.hub = HubLink(wb)                                    # drafts and trial devices are the live Hub's: the engine asks it
                        engine.physical_devices = wb.deploy.physical_devices       # a new app is first tried on copies of the devices you have
                    vibe_web.mount(srv, engine)
            srv.vibe = engine is not None       # /vibe.json names vibe.js only when "say one sentence" is really mounted
            await srv.start()
            shown = host if ":" not in host else "[%s]" % host
            url = "http://%s:%d/" % (shown, srv.port)
            say(T("cli.ui.url") + url)
            if not is_loopback(host):
                say(T("cli.ui.no_login"))
            say(T("cli.ui.bye"))
            if ready:
                ready(url, info)
            waiters = {asyncio.create_task(stop.wait())}
            if mode == "own":
                watcher = asyncio.create_task(_watch_production(hub_file, own_info, adopted))
                waiters.add(asyncio.create_task(adopted.wait()))
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            for w in waiters:
                w.cancel()
        finally:
            if watcher is not None:
                watcher.cancel()
            if engine is not None:
                await engine.close()
            if srv is not None:
                await srv.stop()
            if wb is not None:
                await wb.stop()
            if stack is not None:
                await stack.stop()
            if wrote_hubfile is not None and own_info is not None:
                hubfile.remove_if(wrote_hubfile, own_info["pid"], own_info["port"])   # only ever our own file
        if not adopted.is_set() or stop.is_set():
            break
    return 0
