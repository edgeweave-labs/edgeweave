"""The Hub's push of an app to a device, end to end on one machine: a production Hub (hub/deploy.py with its state folder), the Hub's installer (hub/appinstall.py), a simulated Metalio node
on the Hub, and behind that node the firmware's own system layer (build/fw/edgeweave-sys-host: firmware/ew_system/install.c and the app loader), with a folder for the SD card and one for the
internal storage. Nothing of the installer is reimplemented for the test: the node's `sys.install` answers are the C code's."""
import asyncio

from hub.appinstall import AppInstaller
from hub.client import RpcError
from tests.support_apps import LUA, TOML
from tests.support_deploy import TOKEN, ProdEnv
from tests.support_sys import SysHost

PDA = "metalio-e-ink4"


class DeviceBridge:
    """The source of a simulated node's `sys.install` (sim/node.py SysInstall): every call goes to the device program. The device's ui task runs between two calls (a few milliseconds
    of device time), the way it does on hardware. `damage(method, args)` may change a call on the way (a corrupted transfer); `calls` is the list of what the device was asked."""

    def __init__(self, host):
        self.host = host
        self.calls = []
        self.damage = None

    async def call(self, method, args):
        self.host.step(10)
        if self.damage is not None:
            args = self.damage(method, dict(args)) or args
        self.calls.append(method)
        r = self.host.install_call(method, args)
        if r is None:
            raise RpcError("no_such_method: sys.install has no method %s" % method)
        return r


class InstallEnv(ProdEnv):
    """A production Hub with hub.apps mounted the way `weave hub --production` does it, and a simulated PDA ("pda") whose installer is the device program."""

    def __init__(self, *a, host_args=(), **kw):
        super().__init__(*a, **kw)
        self.host_args = host_args
        self.host = self.bridge = self.installer = None

    async def _boot(self):
        await super()._boot()
        self.installer = AppInstaller(self.deployer)
        self.control.extensions["apps"] = self.installer

    async def add_pda(self, name="pda", **host_kw):
        host_kw.setdefault("kv", True)                                 # permissions and settings are kept in the small persistent store
        self.host = SysHost(*self.host_args, shots=True, sd=True, internal=True, **host_kw)
        self.host.cmd("start")
        self.bridge = DeviceBridge(self.host)
        await self.add_node(name, board=PDA, sources={"sys.install": self.bridge})
        return self.host

    async def __aexit__(self, *a):
        try:
            await super().__aexit__(*a)
        finally:
            if self.host is not None:
                self.host.close()

    async def apps(self, method, timeout=60, **args):
        return await self.tool.rpc(self.tool.hub_id, "apps", method, args, timeout=timeout)

    def commit_app(self, app, version, label="HELLO", subject=None):
        """A new commit of a device test app in the workspace (its own git repository): the version a person would install."""
        return self.repo.commit(app, subject or "%s %s" % (app, version), toml=TOML % {"id": app, "name": app, "mark": "T", "version": version}, lua=LUA,
                                extra={"util.lua": 'return { label = "%s" }\n' % label})

    def device_apps(self, name="pda"):
        return self.deployer.data.get("device_apps", {}).get(name, {}).get("apps", {})
