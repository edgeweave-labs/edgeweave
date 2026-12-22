import asyncio
import functools

from hub.client import Client
from hub.hub import Hub

TOKEN = "test-token"


def temp_decl(cap_id="t", topic=0x100):
    return {"id": cap_id, "kind": "sense.temperature", "spec": {}, "data": {"value": topic}, "methods": []}


def screen_decl(cap_id="screen", topic=None):
    return {"id": cap_id, "kind": "display.scene", "data": {}, "methods": ["show", "snapshot"],
            "spec": {"width": 20, "height": 20, "palette": ["white", "black"], "font_tiers": ["small"],
                     "max_elements": 4, "max_mask_bytes": 50, "refresh": "fast", "sleepy": False}}


def asynctest(fn):
    @functools.wraps(fn)
    def wrapper(self):
        async def go():
            async with HubEnv(self) as env:
                await asyncio.wait_for(fn(self, env), 15)
        asyncio.run(go())
    return wrapper


class HubEnv:
    def __init__(self, case, **hub_kw):
        self.case = case
        self.hub = Hub(TOKEN, **hub_kw)
        self.clients = []

    async def __aenter__(self):
        await self.hub.start()
        return self

    async def __aexit__(self, *a):
        for c in self.clients:
            try:
                await c.close()
            except Exception:  # noqa: BLE001
                pass
        await self.hub.stop()

    async def client(self, name, caps=None, token=TOKEN, **kw):
        c = Client(name, "test-board", caps or [], token, **kw)
        await c.connect("127.0.0.1", self.hub.port)
        self.clients.append(c)
        return c

    async def tool_inject(self, node, cap, value):
        """Somebody uses the device (a stand-in, tests/fake_device/node.py): what the device itself would report."""
        c = await self.client("tool-%d" % len(self.clients), [])
        await c.watch_directory()
        r = await c.rpc(c.find_node(node)["node_id"], "sim", "inject", {"cap": cap, "value": value})
        assert r.get("ok"), r

    @property
    def trace(self):
        return self.hub.trace
