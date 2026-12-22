"""Providers of the demonstration plugin: they use the same Provider base class and registry as the core's own."""
from hub.client import RpcError
from plugins.provider import Provider


class DemoCounter(Provider):
    """demo.counter: the source (a plain dict here) comes from make_source, so tests can inject a different one."""

    @classmethod
    def make_source(cls, node, sandbox):
        return {"count": 0, "mode": "up", "sandbox": sandbox}

    @staticmethod
    def spec_defaults(node):
        return {"start": node.source("demo.counter")["count"]}

    def m_bump(self, args):
        src = self.source
        by = args.get("by", 1)
        if by < 0:
            raise RpcError("bad_by: by must not be negative")
        src["count"] += by if src["mode"] == "up" else -by
        return {"ok": True, "reading": {"count": src["count"], "mode": src["mode"]}}

    def m_read(self, args):
        src = self.source
        return {"reading": {"count": src["count"], "mode": src["mode"]}}

    def status_builtins(self):
        async def count():
            return str(self.source["count"])
        return {"demo.count": count}


def register(reg):
    reg.add("demo.counter", DemoCounter)
