"""weave ui 的工作階段：有執行中的 Hub 就接上去；沒有就在行程內起同一套 live Hub（hub/stack.py，自己的狀態資料夾在連線檔旁邊的 ui-state，絕不用正式 Hub 的狀態資料夾）。
結束時只收掉自己起的東西。

The connection file: who may write where is decided in cli/hubowner.py (our own Hub never writes the file of a Live Hub, also not while that one is starting or stopped). The search follows the same
rule as every command (cli/hubfile.py): the Live Hub's file first, then the file that was passed in. When a Live Hub has written its file, the workbench ends its own Hub and attaches to the Live one,
whichever of the two was started first. A Hub file that was explicitly named (--hub-file or WEAVE_HUB_FILE) is never switched away from.
"""
import asyncio
import contextlib
import os
import signal
from pathlib import Path

from cli import hubfile, hubowner
from cli.lang import T
from hub.stack import Interrupted, Stack
import plugins
from plugins import offers, sources as plugin_sources
from workbench import server
from workbench.core import Workbench

ROOT = Path(__file__).resolve().parent.parent
ADOPT_POLL = 0.5                 # how often an own-Hub workbench re-checks whether the Live Hub has claimed its file (state check, not a startup delay: correctness never depends on it)


def _live_file(state_dir):
    """The Live Hub's connection file for this workbench: the explicit folder's, else the default one.

    The same place cli/hubfile.py points an unnamed command at (a --state-dir flag, else EDGEWEAVE_STATE_DIR, else the default state folder).
    """
    from hub.deploystate import default_state_dir
    sd = state_dir or os.environ.get("EDGEWEAVE_STATE_DIR")
    return Path(sd).expanduser() / "hub.json" if sd else default_state_dir() / "hub.json"


async def _watch_live(live, own_info, adopted):
    """Set `adopted` once the Live Hub's file describes a live production Hub that is not ours."""
    while True:
        await asyncio.sleep(ADOPT_POLL)
        raw = hubfile.read_raw(live)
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


async def run(host="127.0.0.1", port=0, hub_file=hubfile.DEFAULT, allow_hosts=(), say=print, ready=None, stop_event=None, vibe=True, vibe_engine=None,
              front=None, state_dir=None):
    """ready(url, info)：伺服器起來後呼叫（測試用）。stop_event：外面可以叫它結束。
    state_dir：要接上的正式 Hub 的狀態資料夾（預設是預設狀態資料夾）。自己起的 Hub 一律用連線資訊檔旁邊的 ui-state，絕不用這個資料夾。
    vibe：掛上「說一句話做出功能」（vibe/）；vibe_engine：測試可以放自己的引擎（假 agent）。
    front: see workbench/httpd.py; for a program that embeds the workbench. What such a program offers is set in plugins/offers.py before this is called."""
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
    is_named = bool(getattr(hub_file, "named", False))
    live = _live_file(state_dir)      # an unnamed workbench follows the same search as every command: the Live Hub's file first
    while True:                                     # one iteration per backend generation (own, then attached after adoption)
        stack = None
        wrote_hubfile = None
        own_info = None
        wb = srv = engine = None
        watcher = None
        adopted = asyncio.Event()
        try:
            try:
                attached = hub_file if is_named or not hubfile.is_live(live) else live
                info = hubfile.read(attached)
                mode = "attached"
                say(T("cli.ui.attached", host=info["host"], port=info["port"], path=attached))
            except hubfile.NoHub:
                try:
                    plugins.ensure_workspace()            # the workspace exists before the app list is read, so apps vibe makes later are found
                except (OSError, plugins.PluginError):
                    pass                                  # no usable workspace: the examples are still listed
                # Our own Hub keeps its state beside the file it claims (ui-state), never in a Live Hub's state folder.
                starting = Stack(Path(hub_file).with_name("ui-state"), stop=stop)
                try:
                    stack = await starting.start()
                except Interrupted:
                    break
                info = {**stack.info, "pid": os.getpid(), "mode": "ui"}      # not "production": that claim is the Live Hub's (cli/hubowner.py)
                wrote_hubfile, own_info = hubowner.claim(info, hub_file, stack.state.path, beside=True), info
                mode = "own"
                say(T("cli.ui.own_hub", port=stack.hub.port))

            wb = Workbench(info, plugin_sources.board_dirs(), mode)
            if mode == "attached":
                wb.reload_info = lambda: hubfile.read(attached)      # after the Hub restarts it writes a new token (and maybe port) here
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
            if mode == "own" and not is_named:
                watcher = asyncio.create_task(_watch_live(live, own_info, adopted))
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
                hubowner.withdraw(own_info, wrote_hubfile)   # only ever our own file
        if not adopted.is_set() or stop.is_set():
            break
    return 0
