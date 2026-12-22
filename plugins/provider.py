"""The base class of a capability provider: what a node (a service node on this computer, hostnode/) runs to answer for one capability. The platform's own
providers and a plugin's are written the same way (docs/guides/write-a-plugin.md)."""
from hub.client import RpcError


class Provider:
    """一個能力的假實作。methods 的實作是 m_<name>(args) -> result dict；失敗丟 RpcError。"""

    def __init__(self, node, cap_id, kind, spec):
        self.node, self.cap_id, self.kind, self.spec = node, cap_id, kind, spec
        self.topics = {}

    # Optional hooks. A provider that needs a backing source (a command runner, a cache, a network client) builds it in
    # make_source; the node caches it per kind, lets tests inject one (FakeDevice(sources={kind: obj})) and closes it on
    # shutdown. sandbox=True means "not production": return a source that answers from fixtures and never touches the host.
    @classmethod
    def make_source(cls, node, sandbox):
        return None

    @property
    def source(self):
        return self.node.source(self.kind)

    async def on_connect(self):
        """Called once the node is connected to the Hub (start warm-up work here)."""

    async def on_close(self):
        """Called when the node shuts down (stop background work here; sources are closed by the node)."""

    async def publish(self, data_name, value):
        await self.node.publish_data(self.cap_id, data_name, value)

    async def inject(self, value):
        raise RpcError("bad_inject: %s 不能注入" % self.kind)
