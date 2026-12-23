"""Which device each name of `owner_apps` stands for (docs/reference/configuration.md, "Apps that may decide for you").

The owner writes a name into the setting, but means the device that has it. A name can move: a device is removed, its time to be restored runs out, and another device is paired under the same name.
So the Hub remembers, for every named device, the key that the first device with this name proved after it was named, and only that key has the right from then on (hub/perms.py `Policy`).
Naming it again (`weave config set owner_apps ...`), or taking it off the list and putting it back, starts anew.

The record is `<state>/owner_devices.json`: {device name: key id}. The key id is made from the key (hub/auth.py `key_id`) and does not give it away. A record that cannot be read opens nothing:
no named device has the right until the owner names them again. Without a path (a Hub that keeps no state) it lives as long as the Hub.
"""
import json
from pathlib import Path

from hub.storage import Storage, write_file

FILE = "owner_devices.json"


def forget(state_path):
    """The owner writes the list anew: the devices with these names are taken as they come."""
    (Path(state_path) / FILE).unlink(missing_ok=True)


class OwnerDevices:
    def __init__(self, names=(), state_path=None):
        self.names = frozenset(names)
        self.path = Path(state_path) / FILE if state_path is not None else None
        self.storage = Storage()                                 # a Hub puts its own here: one order for all files of the Hub
        self.known, self.problem = {}, None
        try:
            stored = self._read()
        except (OSError, ValueError) as e:
            self.problem = "%s: %s" % (self.path, e)
            return
        self.known = {n: k for n, k in stored.items() if n in self.names}
        if self.known != stored:                                 # who is not named any more is forgotten
            try:
                self._write(self.known)                          # before the Hub serves anybody
            except OSError as e:
                self.problem = "%s: %s" % (self.path, e)

    def _read(self):
        if self.path is None:
            return dict(self.known)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(raw, dict) or not all(isinstance(k, str) and k for k in raw.values()):
            raise ValueError("not a list of device names and key ids")
        return raw

    def _write(self, known):
        if self.path is not None:
            write_file(self.path, json.dumps(known, sort_keys=True) + "\n")

    async def proved(self, name, key_id):
        """A device proved this key under this name. The first one after the name was named is the device the owner means, and that is on the disk before it has the right: this device waits
        for it, once, and nobody else (hub/storage.py). Returns whether this is that device (True for a name that is not named)."""
        if name not in self.names:
            return True
        if name not in self.known and self.problem is None:
            try:
                await self.storage.run(self._remember, name, key_id)
            except (OSError, ValueError):
                pass                                             # `problem` says it
        return self.is_it(name, key_id)

    def _remember(self, name, key_id):
        """In the thread of hub/storage.py, one after the other: who comes in under the name at the same moment finds it taken."""
        if name in self.known or self.problem is not None:
            return
        try:
            self._write({**self._read(), name: key_id})          # what stands in the file now: `forget` may have been called since the start
        except (OSError, ValueError) as e:
            self.problem = "%s: %s" % (self.path, e)             # not remembered means that the next one would be taken for it: nobody then
            raise
        self.known[name] = key_id

    def is_it(self, name, key_id):
        return key_id is not None and self.known.get(name) == key_id
