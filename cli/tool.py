"""What several commands share: the built files, a connection to the Hub, a device by name, a device program that runs in the foreground."""
import asyncio
import signal
import subprocess
import sys
from pathlib import Path

from cli import hubfile
from cli.lang import T
from cli.report import die

ROOT = Path(__file__).resolve().parent.parent


def ensure_built(*targets):
    missing = [t for t in targets if not (ROOT / t).exists()]
    if missing or not (ROOT / "build" / "gen" / "contract_defs.py").exists():
        r = subprocess.run(["make", "-s"] + (missing or ["gen"]), cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(T("cli.build_failed") + r.stdout + r.stderr)


def say_choice(a):
    """Name the Hub a command picked when it picked one of two live ones (stderr: --json stdout stays clean)."""
    note = hubfile.choice_note(a)
    if note:
        print(note, file=sys.stderr, flush=True)


def run_node(a, cls_of_node):
    """Connect a node of this class (its arguments: board, name, fixture, sandbox) and keep it until Ctrl-C or until the Hub goes away."""
    try:
        info = hubfile.read_for(a)
    except hubfile.NoHub as e:
        return die(str(e), a.json, 1)
    say_choice(a)

    async def go():
        from plugins import registry
        registry.load_providers()
        sources = {}
        for item in a.fixture:
            kind, _, path = item.partition("=")
            cls = registry.get(kind)
            if cls is None or not hasattr(cls, "source_from_fixture"):
                raise SystemExit(T("cli.sim.bad_fixture", item=item))
            sources[kind] = cls.source_from_fixture(path)
        n = cls_of_node(a.board, a.name, info["token"], sources=sources, sandbox=a.sandbox)
        await n.connect(info["host"], info["port"])
        print(T("cli.sim.connected", name=n.name, nid=n.client.node_id, boot=n.client.boot_id, caps=T("cli.list_sep").join(c["id"] + "(" + c["kind"] + ")" for c in n.caps)), flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        closed = asyncio.ensure_future(n.wait_closed())
        waiter = asyncio.ensure_future(stop.wait())
        await asyncio.wait([closed, waiter], return_when=asyncio.FIRST_COMPLETED)
        if closed.done():
            print(T("cli.sim.hub_closed"), flush=True)
        await n.close()
        return 0
    try:
        return asyncio.run(go())
    except (ConnectionError, OSError, ValueError, FileNotFoundError) as e:
        return die(T("cli.sim.cannot", err=e), a.json, 1)


async def with_tool(a, fn):
    """await fn(client) with a tool connection to the Hub (cli/hubfile.resolve: the one rule for every command)."""
    say_choice(a)
    info = hubfile.read_for(a)
    c = await hubfile.tool_client(info)
    try:
        return await fn(c)
    finally:
        await c.close()


def find(c, ref):
    """The directory entry of a device (name or id); LookupError with the names there are."""
    n = c.find_node(ref)
    if n is None:
        names = T("cli.list_sep").join(x["name"] for x in c.directory["nodes"]) or T("cli.find.none")
        raise LookupError(T("cli.find.missing", ref=ref, names=names))
    return n
