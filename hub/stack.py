"""The live Hub with everything that belongs to it, as one object: `weave hub --production`, a standalone `weave ui` and the tests start it the same way.

The Hub, the state folder (one Hub per folder: a lock file), the trace, the deploy interface (`hub.deploy`, with the fleet of simulated devices and
the drafts), the device list (`hub.devices`), the apps on devices (`hub.apps`), firmware updates, the settle step for sleeping devices, the stability
records. It prints nothing and installs no signal handler: the caller does that.
"""
import asyncio
import secrets
from pathlib import Path

import plugins
from hub import auth as hub_auth
from hub import service
from hub.control import HubControl
from hub.deploy import Deployer
from hub.deploystate import StateDir
from hub.hub import Hub
from hub.perms import Policy
from hub.trace import Trace


class Interrupted(Exception):
    """Somebody asked the stack to end before it was up. Everything that had been started is ended."""


class Stack:
    def __init__(self, state_dir, workspace=None, port=0, listen_lan=None, secrets_file=None, sources=None, stop=None):
        """state_dir: the state folder. workspace: another folder of apps for this run (default: the app sources of the configuration).
        listen_lan: "ADDRESS:PORT" for physical devices (needs keys: the secrets file and the pairing file).
        stop: an asyncio.Event; set means that the stack is asked to end. From that moment an app that ends was ended (a service manager signals the apps together with the Hub), and a start that is
        under way is given up. The caller still calls `stop()` when the start was over."""
        self.state_dir, self.workspace, self.port = Path(state_dir).expanduser(), workspace, port
        self.listen_lan, self.secrets_file, self.sources = listen_lan, secrets_file, sources
        self.state = self.trace = self.hub = self.deployer = self.control = None
        self.trace_path = None
        self.token = None
        self.asked_to_end = stop if stop is not None else asyncio.Event()
        self._locked = False

    @property
    def info(self):
        h = self.hub
        info = {"host": "127.0.0.1", "port": h.port, "token": self.token, "mode": "production", "state_dir": str(self.state.path), "platform": h.platform, "plugins": plugins.loaded_ids()}
        if h.lan_port:
            info.update(lan_host=h.lan[0], lan_port=h.lan_port)       # ble-bridge connects here (physical nodes use HMAC, not the token)
        return info

    async def start(self):
        """Up, or an error and nothing is left running (Interrupted: it was asked to end first)."""
        up, asked = asyncio.ensure_future(self._start()), asyncio.ensure_future(self.asked_to_end.wait())
        try:
            await asyncio.wait({up, asked}, return_when=asyncio.FIRST_COMPLETED)
            if not up.done():
                up.cancel()                                 # `_start` ends what it has started
                await asyncio.wait({up})
            if up.cancelled():
                raise Interrupted
            return up.result()
        except asyncio.CancelledError:                      # the caller itself is cancelled
            up.cancel()
            await asyncio.wait({up})
            raise
        finally:
            asked.cancel()

    async def _start(self):
        modes, owner_apps = plugins.permission_modes(), plugins.owner_apps()      # a mistake in `permissions` stops the start: it must not turn into "auto". One in `owner_apps` only closes (plugins.setting_problems)
        self.state = StateDir(self.state_dir)
        self.state.lock()
        self._locked = True
        try:
            lan_kw = {}
            if self.listen_lan:
                host, _, lport = self.listen_lan.rpartition(":")
                hub_auth.check_listen(host, {"x": b""})
                from hub.devices import load_pairing
                keys = {**load_pairing(self.state.path), **hub_auth.keys_from_env(hub_auth.load_env(self.secrets_file))}      # keys made by `weave device add` / the workbench, then the secrets file
                lan_kw = {"keys": keys, "lan_listen": (host, int(lport or 0))}
            self.token = secrets.token_hex(16)
            self.trace_path = self.state.new_trace_path()
            self.trace = Trace(self.trace_path, max_events=5000)
            from hub.nightwash import NightWash
            self.hub = Hub(self.token, trace=self.trace, port=self.port, policy=Policy(modes, modes, owner_apps, self.state.path), night_wash=NightWash.from_env(state_path=self.state.path / "nightwash.json"), **lan_kw)   # once a night the screens that can are washed white (hub/nightwash.py)
            await self.hub.start()
            self.control = HubControl(self.hub, self.state.path / "no-dev-apps")      # the live Hub runs no app of a development folder: installed versions, and drafts on simulated devices
            from plugins import sources as plugin_sources
            if self.sources is not None:
                srcs = self.sources
            elif self.workspace:
                srcs = [plugin_sources.workspace_source(Path(self.workspace).expanduser()), plugin_sources.examples_source()]
            else:
                srcs = plugin_sources.app_sources()
            self.deployer = Deployer(self.hub, self.state, sources=srcs, asked_to_end=self.asked_to_end.is_set)    # the workspace (every app its own repository), the examples (the platform repository)
            self.control.extensions["deploy"] = self.deployer
            from hub.firmware import FirmwareManager
            fwmgr = FirmwareManager(self.hub, self.state.path / "firmware", state_dir=self.state.path)   # firmware announcements in <state>/firmware/latest.json
            self.control.extensions["firmware"] = fwmgr            # the update screen of a device: is there a new one, update now, cancel (hub.firmware, hub/firmware.py)
            from hub.settle import HubSettle
            HubSettle(self.hub, fwmgr, starting=self.deployer.starting_on)      # after a node wakes and the queue is sent, tell it "no more" (node.sleep.settled)
            from hub.nodehealth import NodeHealth
            NodeHealth(self.hub, self.state.path)                      # evidence of abnormal reboots in <state>/nodes/<name>/resets.jsonl (weave device health reads it)
            from hub.opslog import OpsLog
            OpsLog(self.hub, self.state.path)                          # what the owner's tools did to each device: <state>/nodes/<device>/ops.jsonl (weave device ops reads it)
            await self.deployer.start()
            from hub.devices import Devices
            devices = Devices(self.deployer)                      # my devices: rename, remove (undoable), restore, and the simulated ones (hub/devices.py)
            self.control.extensions["devices"] = devices
            from hub.serialdecode import SerialDecode
            self.control.extensions["serial"] = SerialDecode(self.hub, self.control, self.state.path / "firmware")   # decodes a crash text from the serial port (hub.serial, hub/serialdecode.py)
            from hub.launcher import Launcher
            self.control.extensions["launcher"] = Launcher(self.hub, self.control)   # the apps of launcher devices (hub.launcher, hub/launcher.py)
            devices.settle_records()
            devices.expire()
            from hub.appinstall import AppInstaller
            self.control.extensions["apps"] = AppInstaller(self.deployer)   # apps on devices: catalogue, install, update, roll back, remove (hub/appinstall.py)
        except BaseException:
            await self.stop()
            raise
        return self

    def unwritten(self):
        """What still has to be written, in words, or None (hub/service.py)."""
        return service.in_words([part.waiting() for part in (self.hub and self.hub.storage, self.trace) if part])

    async def stop(self):
        """Ends when everything that was handed over is on the disk, however long that takes; everything else has a limit. A part that fails (a plugin's devices) does not keep the next from its turn."""
        with service.still_writing(self.unwritten):
            try:
                if self.deployer is not None:
                    await self.deployer.shutdown()
            finally:
                try:
                    if self.hub is not None:
                        await self.hub.stop()
                        self.hub.storage.drain()          # what a part that was ending handed over at the last moment
                finally:
                    if self.trace is not None:
                        self.trace.close()
                    if self._locked:
                        self.state.unlock()
                        self._locked = False
