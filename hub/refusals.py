"""Devices whose declaration the Hub refused: who, why, and which side has to be updated.

The rule itself is not here and stays strict (hub/hub.py `_check_manifest_payload`, `check_manifest`; the evolution rule is in the SDK's docs/capability-contract.md). This is only the memory of
what it refused, so that a person sees "this device needs a firmware update" and not a device that never appears. hub.devices `list` hands it out (the `refused` field of a row).

- One record per device name, written only for a peer that has authenticated (HMAC: the name that owns the key, whatever the declaration says; the local listener: the Hub's token). The caller checks that.
- In memory only: a device that is refused tries again, so a restarted Hub learns it again at the next attempt.
- Bounded: MAX_DEVICES names (the oldest goes), and every text that comes from the device is cut.
- The record goes when the device next connects with a declaration that passes.
"""
import time

import contract

MAX_DEVICES = 64
MAX_CAPS = 16
NAME_MAX = 64
REASON_MAX = 300
WORD_MAX = 64


def side(raw, have):
    """Which side has to be updated, from the declaration as it was read (`raw`; None when it could not be read) and the Hub's contract_version:
    "device" (it declared an older contract; declaring nothing is version 0), "hub" (it declared a newer one), "mistake" (the same version, or no version that can be read: the firmware is wrong)."""
    declared = contract.declared_version(raw)
    if declared is None:
        return "device" if isinstance(raw, dict) and "contract_version" not in raw and have > 0 else "mistake"
    return "device" if declared < have else "hub" if declared > have else "mistake"


def cap_side(whole, unknown):
    """The same for one refused capability; `whole` is what `side` says of its device. A kind the Hub's contract does not have (`unknown`) is no mistake of the firmware when the versions are equal,
    because a new kind does not raise contract_version: "kind" (a newer Hub knows it, or the plugin that defines it is not loaded)."""
    return "kind" if unknown and whole == "mistake" else whole


def _cut(v, n):
    v = str(v)
    return v if len(v) <= n else v[:n - 1] + "…"


class Refusals:
    def __init__(self, version, clock=time.time):
        self.version, self.clock = version, clock
        self.by_name = {}                      # device name -> record, the oldest first

    def get(self, name):
        return self.by_name.get(name)

    def clear(self, name):
        self.by_name.pop(name, None)

    def device(self, name, raw, reason):
        """The whole declaration was refused."""
        self._put(name, raw, "device", reason, [], side(raw, self.version))

    def caps(self, name, manifest, bad):
        """The device is connected, some of its capabilities were refused: `bad` is [{"id", "kind", "reason", "unknown"}] (Hub.check_manifest).
        Each one says for itself which side has to change; the record as a whole says "kind" only when nothing else is wrong."""
        whole = side(manifest, self.version)
        caps = [{**c, "update": cap_side(whole, c["unknown"])} for c in bad]
        self._put(name, manifest, "caps", "", caps, "kind" if caps and all(c["update"] == "kind" for c in caps) else whole)

    def _put(self, name, raw, what, reason, caps, update):
        if not isinstance(name, str) or not 0 < len(name) <= NAME_MAX or not name.isprintable():
            return
        declared = contract.declared_version(raw)
        if declared is None and isinstance(raw, dict) and "contract_version" not in raw:
            declared = 0
        sdk = raw.get("sdk_version") if isinstance(raw, dict) else None
        self.by_name.pop(name, None)
        self.by_name[name] = {"at": self.clock(), "what": what, "declared": declared, "sdk_version": _cut(sdk, WORD_MAX) if isinstance(sdk, str) and sdk else None,
                              "hub": self.version, "update": update, "reason": _cut(reason, REASON_MAX),
                              "caps": [{"id": _cut(c["id"], WORD_MAX), "kind": _cut(c["kind"], WORD_MAX), "reason": _cut(c["reason"], REASON_MAX), "update": c["update"]} for c in caps[:MAX_CAPS]]}
        while len(self.by_name) > MAX_DEVICES:
            del self.by_name[next(iter(self.by_name))]
