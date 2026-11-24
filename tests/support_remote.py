"""An app on a device that uses the Hub's capabilities, end to end on one machine: a production Hub (hub/deploy.py, with hub.apps and hub.bind mounted), and the device is the firmware's own
system layer (build/fw/edgeweave-sys-host: node_core, BorrowLink and firmware/ew_system, the same C that runs on the board) connected to that Hub over a real TCP session. Nothing of the
device's side of the binding is reimplemented here: the app's needs, the call, the answer, the permission question all go through the C code and the Hub's Python."""
import asyncio

from hub import ids
from tests.support import ROOT
from tests.support_apps import place
from tests.support_deploy import TOKEN
from tests.support_install import InstallEnv
from tests.support_sys import SysHost

APPS = ROOT / "tests" / "apps"                      # the apps that use the Hub's capabilities: on the device's card, the way a person's own apps are (they are not system apps)


def count(host, text):
    return sum(1 for line in host.logs if text in line)


def last(host, text):
    return [line for line in host.logs if text in line][-1]


class RemoteEnv(InstallEnv):
    """InstallEnv, but the device is connected to the Hub for real (its node_core runs on its own thread) instead of being a simulated node with a bridge."""

    async def add_device(self, name="pda", **host_kw):
        host_kw.setdefault("kv", True)                                       # the owner's answers (permissions) are kept in the small persistent store
        self.host = SysHost(*self.host_args, shots=True, sd=True, internal=True, hub=(self.hub.port, TOKEN, name), **host_kw)
        self.device = name
        for app in ("t_hubapps", "t_hubsub"):
            place(self.host.sd_dir, APPS / app)
        await self.host.acmd("start")
        await self.wait_for(lambda: ids.node_id_for(name) in self.hub.directory.nodes)
        return self.host

    @property
    def device_id(self):
        return ids.node_id_for(self.device)

    def ask_answer(self, allow):
        """Where the owner touches the question page (the same places as tests/test_app_api.py): 允許 or 不允許."""
        return (120, 330) if allow else (360, 330)

    async def tap(self, y, x=100):
        await self.host.acmd("touch tap %d %d" % (x, y))

    async def start_app(self, app, text):
        """Launch the app on the device and wait until its main has run (the launch binds with the Hub first)."""
        before = count(self.host, text)
        await self.host.acmd("launch %s" % app)
        await self.host.pump(lambda: count(self.host, text) > before)

    async def answer_the_question(self, allow, app, text):
        """The app was refused with `ask:`: the device shows its question page; the owner answers and the app is started again (it binds again, with the answer)."""
        await self.host.pump(lambda: self.host.info()["fg_id"] == "ask")
        before = count(self.host, text)
        x, y = self.ask_answer(allow)
        await self.host.acmd("touch tap %d %d" % (x, y))
        await self.host.pump(lambda: self.host.info()["fg_id"] == app and count(self.host, text) > before)

    async def cut_the_hub(self):
        """The Hub is not reachable any more: it closes the device's session and refuses it until `bring_back_the_hub`."""
        self._token = self.hub.token
        self.hub.token = "not-the-device-token"
        self.hub.registry[self.device_id].ep.close()
        await self.wait_for(lambda: self.device_id not in self.hub.directory.nodes)

    async def bring_back_the_hub(self):
        self.hub.token = self._token
        await self.wait_for(lambda: self.device_id in self.hub.directory.nodes, timeout=15)
