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
owner named that device and that app (the `owner_apps` setting) and the connection proved the key of the device the owner meant (`Subject.key`). Everybody else is refused: apps that run on the Hub, a
node that names no app, a device that came in with the token, an app that is not named. With no `owner_apps` only OWNER passes. The refusal is `denied: ` and a sentence that an app can show as it is.
The device is its key, not its name: a name can go to another device, so the Hub remembers the key that goes with each named one (hub/ownerdevices.py), and another key under that name has no right.
The list names an app by its device and id, not by what is in it. So whoever could put another package under that id would decide in the owner's name after all, and with `control` on `auto` every
node may call `sys.install`. That is why the calls that exchange what a named app is (REPLACES) are for OWNER and HUB (the Hub's own installer, which takes packages from the owner's sources only)
when a named app is what they hit, whatever the mode; not even a named app may. For the firmware every named app of the device counts: another firmware need not keep any of the rules.
Which devices there are is not for a device or an app to say either, whichever device it is about: to make a key, to withdraw one, to remove a device or to bring it back (OWNERS_CALLS) is for OWNER and
HUB, whatever the mode. No app can need these calls (`hub.devices` is not in the pool that apps bind from).
Pushing pieces (`chunk`, `finish`, `commit`) needs no line there: the device checks them against the hashes and the id of its `begin`.

A plain node gets `denied:` for none of its own methods but the marked ones (its class refusals are `permission_denied:`), so a provider can find out whether the Hub it is connected to holds such a call back: it makes the call itself.

The modes come from the `permissions` setting of edgeweave.toml (plugins/loader.py `permission_modes`; docs/reference/configuration.md) and are read when the Live Hub starts.
"""
import re
from collections import namedtuple

from hub.ownerdevices import OwnerDevices

AUTO, ASK, DENY = "auto", "ask", "deny"
OWNER, HUB, APP, DEVICE_APP, DEVICE = "owner", "hub", "app", "device_app", "device"

OWNER_ONLY = "owner_only"              # not a mode of a class: why a method that is the owner's decision was refused
NAMED_APP = "named_app"                # the same: why a call that would replace an app the owner named was refused
OTHER_KEY = "other_key"                # the same: the app is named, but the device with that name is not the one the owner meant
OWNERS_TOOL = "owners_tool"            # the same: why a call that only the owner's own tools make was refused
REASONS = (OWNER_ONLY, NAMED_APP, OTHER_KEY, OWNERS_TOOL)

# The calls after which a device runs something else: the argument with the app's id; None: all the apps of the device.
REPLACES = {("sys.install", "begin"): "id", ("sys.install", "remove"): "id", ("sys.install", "rollback"): "id", ("sys.firmware", "begin"): None, ("sys.firmware", "rescue"): None}
# The calls to the Hub that say which devices there are.
OWNERS_CALLS = {("hub.devices", m) for m in ("pair", "unpair", "remove", "restore")}
APP_ID = re.compile(r"[A-Za-z0-9_-]+")

# at: (device, app id) of an app on a device; key: which key its connection proved (hub/auth.py `key_id`), None for one that came in without.
Subject = namedtuple("Subject", "kind name approved answered at key", defaults=(frozenset(), False, None, None))


# The class of the device's per-app answer (net, control, ...) for a permission class of the contract; a class that is not here has no question on the device.
DEVICE_CLASS = {"control": "control", "network": "net", "overlay": "overlay", "mic": "mic"}


def device_app(name, category, at=None, key=None):
    """The subject of an app that runs on a device."""
    return Subject(DEVICE_APP, name, answered=category in DEVICE_CLASS, at=at, key=key)


class Policy:
    def __init__(self, categories, modes=None, owner_apps=(), state_path=None):
        """owner_apps: {(device, app id)}, the apps that may decide in the owner's name. state_path: the state folder, where the Hub remembers which devices these are; None: only as long as it runs."""
        self.owner_apps = frozenset(owner_apps)
        self.devices = OwnerDevices({d for d, _ in self.owner_apps}, state_path)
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
        return subject.kind == OWNER or (self.named(subject) and self.devices.is_it(subject.at[0], subject.key))

    def named(self, subject):
        """An app on a device that proved a key, both with the names that the owner wrote down. Whether it is that device too: `speaks_for_owner`."""
        return subject.kind == DEVICE_APP and subject.key is not None and subject.at in self.owner_apps

    def replaces(self, device, kind, method, args):
        """The app of `owner_apps` that this call to `device` would replace, as (device, app id); (device, None) for all of them (the firmware); None: no named app is hit."""
        named = {app.lower() for d, app in self.owner_apps if d == device}
        if not named or (kind, method) not in REPLACES:
            return None
        arg = REPLACES[kind, method]
        if arg is None:
            return device, None
        app = args[arg]
        # a card may not tell upper from lower case, and an id that is none could be read as another one there (a NUL ends a word)
        return (device, app) if app.lower() in named or not APP_ID.fullmatch(app) else None

    def decide(self, category, subject, owner_decision=False, replaces=None, owners_tool=False):
        """(allowed, mode): the one decision. A kind of subject this table does not know is refused in mode ask. `owner_decision`: the method is one that only the owner, or an app the owner
        named, may call; `replaces`: what the method of this name says of the call; `owners_tool`: the call is one of OWNERS_CALLS. The mode of the class still applies on top."""
        mode = self.modes[category]
        if replaces is not None and mode != DENY and subject.kind not in (OWNER, HUB):
            return False, NAMED_APP
        if owners_tool and mode != DENY and subject.kind not in (OWNER, HUB):
            return False, OWNERS_TOOL
        if owner_decision and mode != DENY and not self.speaks_for_owner(subject):
            return False, OTHER_KEY if self.named(subject) else OWNER_ONLY
        if mode != ASK:
            return mode == AUTO, mode
        return (subject.kind in (OWNER, HUB) or (subject.kind == APP and category in subject.approved) or (subject.kind == DEVICE_APP and subject.answered)), mode


def why_refused(label, category, mode, subject, replaces=None):
    """The error of a reply for a refusal. `ask:` is said only to an app of this Hub: a device that reads `ask:` opens its question page (SDK firmware/ew_system/remote.c), and its answer
    could not change this."""
    if mode == OWNER_ONLY:
        return "denied: 只有主人准許的 App 能代替主人決定，%s不在名單裡（主機設定 owner_apps）" % (subject.name.split(":", 1)[-1].replace("@", "（", 1) + "）" if subject.kind == DEVICE_APP else "這裡")
    if mode == OTHER_KEY:
        return "denied: 現在的 %s 不是主人准許的那一台（金鑰不同），主人要重新設定 owner_apps 再重啟主機" % subject.at[0]
    if mode == OWNERS_TOOL:
        return "denied: 只有主人自己的工具能配對、移除或還原裝置"
    if mode == NAMED_APP:
        device, app = replaces
        if app is None:
            return "denied: %s 上有可以代替主人決定的 App，只有主人的工具和主機的更新流程可以換它的韌體（主機設定 owner_apps）" % device
        return "denied: %s（%s）可以代替主人決定，只有主人的工具和主機的安裝流程可以換掉它（主機設定 owner_apps）" % (app[:27], device)
    if mode == ASK and subject.kind == APP:
        app = subject.name.split(":", 1)[-1]
        return "ask: %s needs the owner's yes for \"%s\"; to approve it: weave deploy %s --confirm %s" % (app, label, app, category)
    if mode == ASK:
        return ("permission_denied: \"%s\" is set to ask on this Hub and a device cannot be approved for it; to allow it: weave config set permissions %s=auto (with the other classes you set), "
                "then restart the Hub" % (label, category))
    return "permission_denied: \"%s\" is not allowed on this Hub (permissions in edgeweave.toml)" % label
