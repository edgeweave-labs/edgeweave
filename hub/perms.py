"""The permission checkpoint: one mode per permission class of the contract (`[permissions]`), and one function that decides (`Policy.decide`).

- `auto` (the default of every class): allowed.
- `deny`: refused, always, whoever asks. The owner's tools too: with control = deny the workbench cannot change anything either; the way back is the settings file and a restart.
- `ask`: an app needs the owner's yes for the class. Who may pass:
    OWNER       the owner's own tool (command line, workbench): the owner is the one acting.
    HUB         the Hub's own work for the owner (read back a picture, change the page of a schedule, push firmware).
    APP         an app that runs on the Hub: when its install approved the class (`weave deploy <app> --confirm <class>`).
    DEVICE_APP  an app that runs on a device: when the device's owner is asked about this class on the device (`answered`); the answer itself is then checked on top (hub/devbind.py).
    DEVICE      a device for itself: no. Nobody can say yes for it; the class has to be auto.

Who is asking is never read from what a peer says (its name, its board). The Hub gives every endpoint its role when the endpoint comes to be (hub/hub.py `Endpoint.role`):
OWNER only for a connection on the local listener that proved the Hub's token and has never declared a capability. The token is made at every start and stands in hub.json, readable by the
owner's account only; an app has no connection of its own (its process speaks over a pipe to the Hub, hub/apphost.py), and a physical device comes in through the listener that takes keys, not
the token. An app's approvals hang on the endpoint the Deployer made for the installed copy, not on the app's id. What this does not separate: a program that runs under the owner's
account and reads hub.json is the owner, for this check as for everything else on this computer.

The modes come from the `permissions` setting of edgeweave.toml (plugins/loader.py `permission_modes`; docs/reference/configuration.md) and are read when the Live Hub starts.
"""
from collections import namedtuple

AUTO, ASK, DENY = "auto", "ask", "deny"
OWNER, HUB, APP, DEVICE_APP, DEVICE = "owner", "hub", "app", "device_app", "device"

Subject = namedtuple("Subject", "kind name approved answered", defaults=(frozenset(), False))


# The class of the device's per-app answer (net, control, ...) for a permission class of the contract; a class that is not here has no question on the device.
DEVICE_CLASS = {"control": "control", "network": "net", "overlay": "overlay", "mic": "mic"}


def device_app(name, category):
    """The subject of an app that runs on a device."""
    return Subject(DEVICE_APP, name, answered=category in DEVICE_CLASS)


class Policy:
    def __init__(self, categories, modes=None):
        self.modes = {c: AUTO for c in categories}
        for k, v in (modes or {}).items():
            self.set(k, v)

    def set(self, category, mode):
        if category not in self.modes:
            raise KeyError("no such permission class: %s" % category)
        if mode not in (AUTO, ASK, DENY):
            raise ValueError("a mode is auto, ask or deny")
        self.modes[category] = mode

    def needs_yes(self, uses, approved):
        """The classes of `uses` that wait for the owner's yes: mode ask and not approved yet."""
        return [c for c in uses if self.modes[c] == ASK and c not in approved]

    def decide(self, category, subject):
        """(allowed, mode): the one decision. A kind of subject this table does not know is refused in mode ask."""
        mode = self.modes[category]
        if mode != ASK:
            return mode == AUTO, mode
        return (subject.kind in (OWNER, HUB) or (subject.kind == APP and category in subject.approved) or (subject.kind == DEVICE_APP and subject.answered)), mode


def why_refused(label, category, mode, subject):
    """The error of a reply for a refusal. `ask:` is said only to an app of this Hub: a device that reads `ask:` opens its question page (SDK firmware/ew_system/remote.c), and its answer
    could not change this."""
    if mode == ASK and subject.kind == APP:
        app = subject.name.split(":", 1)[-1]
        return "ask: %s needs the owner's yes for \"%s\"; to approve it: weave deploy %s --confirm %s" % (app, label, app, category)
    if mode == ASK:
        return ("permission_denied: \"%s\" is set to ask on this Hub and a device cannot be approved for it; to allow it: weave config set permissions %s=auto (with the other classes you set), "
                "then restart the Hub" % (label, category))
    return "permission_denied: \"%s\" is not allowed on this Hub (permissions in edgeweave.toml)" % label
