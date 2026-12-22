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

A method may be the owner's own decision (`owner_decision = true` in the contract: to answer a question that was put to the owner, to send words in the owner's name). A class cannot say that:
switching a lamp and approving somebody's work are both `control`. For such a method the class's mode is not enough, not even `auto`: it passes for OWNER, and for an app on a device when the
owner named that device and that app (the `owner_apps` setting) and the device proved its key on this connection (`Subject.at`). Everybody else is refused: apps that run on the Hub, a node that
names no app, a device that came in with the token, an app that is not named. With no `owner_apps` only OWNER passes. The refusal is `denied: ` and a sentence that an app can show as it is.
A plain node gets `denied:` for nothing else (its class refusals are `permission_denied:`), so a provider can find out whether the Hub it is connected to holds such a call back: it makes the call itself.

The modes come from the `permissions` setting of edgeweave.toml (plugins/loader.py `permission_modes`; docs/reference/configuration.md) and are read when the Live Hub starts.
"""
from collections import namedtuple

AUTO, ASK, DENY = "auto", "ask", "deny"
OWNER, HUB, APP, DEVICE_APP, DEVICE = "owner", "hub", "app", "device_app", "device"

OWNER_ONLY = "owner_only"              # not a mode of a class: why a method that is the owner's decision was refused

# at: (device, app id) of an app on a device whose connection proved the device's key; None for everything else.
Subject = namedtuple("Subject", "kind name approved answered at", defaults=(frozenset(), False, None))


# The class of the device's per-app answer (net, control, ...) for a permission class of the contract; a class that is not here has no question on the device.
DEVICE_CLASS = {"control": "control", "network": "net", "overlay": "overlay", "mic": "mic"}


def device_app(name, category, at=None):
    """The subject of an app that runs on a device."""
    return Subject(DEVICE_APP, name, answered=category in DEVICE_CLASS, at=at)


class Policy:
    def __init__(self, categories, modes=None, owner_apps=()):
        """owner_apps: {(device, app id)}, the apps that may decide in the owner's name."""
        self.owner_apps = frozenset(owner_apps)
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

    def speaks_for_owner(self, subject):
        """Whether this one may make a decision that is the owner's. Never a matter of the modes; nothing named = only the owner's own tool."""
        return subject.kind == OWNER or (subject.kind == DEVICE_APP and subject.at is not None and subject.at in self.owner_apps)

    def decide(self, category, subject, owner_decision=False):
        """(allowed, mode): the one decision. A kind of subject this table does not know is refused in mode ask. `owner_decision`: the method is one that only the owner, or an app the owner
        named, may call; the mode of the class still applies on top."""
        mode = self.modes[category]
        if owner_decision and mode != DENY and not self.speaks_for_owner(subject):
            return False, OWNER_ONLY
        if mode != ASK:
            return mode == AUTO, mode
        return (subject.kind in (OWNER, HUB) or (subject.kind == APP and category in subject.approved) or (subject.kind == DEVICE_APP and subject.answered)), mode


def why_refused(label, category, mode, subject):
    """The error of a reply for a refusal. `ask:` is said only to an app of this Hub: a device that reads `ask:` opens its question page (SDK firmware/ew_system/remote.c), and its answer
    could not change this."""
    if mode == OWNER_ONLY:
        return "denied: 只有主人准許的 App 能代替主人決定，%s不在名單裡（主機設定 owner_apps）" % (subject.name.split(":", 1)[-1].replace("@", "（", 1) + "）" if subject.kind == DEVICE_APP else "這裡")
    if mode == ASK and subject.kind == APP:
        app = subject.name.split(":", 1)[-1]
        return "ask: %s needs the owner's yes for \"%s\"; to approve it: weave deploy %s --confirm %s" % (app, label, app, category)
    if mode == ASK:
        return ("permission_denied: \"%s\" is set to ask on this Hub and a device cannot be approved for it; to allow it: weave config set permissions %s=auto (with the other classes you set), "
                "then restart the Hub" % (label, category))
    return "permission_denied: \"%s\" is not allowed on this Hub (permissions in edgeweave.toml)" % label
