"""What a connection may do that has less than full access: the agent of vibe mode (`Scope`) and an app that is only tried out (`TryOutScope`).

The Hub accepts its main token (full access) or a scoped token minted for one app (`hub.deploy.draft_token`, kept in memory, gone when the Hub restarts).
An endpoint that came in with a scoped token has `ep.scope`, and the Hub asks the scope at the places where it routes a request (`Hub._rpc_request`,
`Hub.subscribe`) and where it hands out events (`HubControl.m_trace_since`). Everything not listed is refused, and the refusal is in the trace:

- a request to a node: only `sim.control.inject` (buttons, sensor values) and `display.scene.snapshot` (reading a screen back), and only on a device
  that is a target of the app's own draft *at the time of the call*;
- a request to the Hub: `hub.control.info`, `hub.control.trace_since` (the events of the app only), `hub.deploy.drafts` and `hub.deploy.draft_start`
  without `nodes` (run my draft again), both for the app of the scope;
- the directory (names and capabilities: what the agent saw in its own Hub before) and the data of its draft devices.

An app nobody has installed yet runs on a try-out device (plugins/tryout.py: a device with an owner), where it asks the Hub by itself over the device's own connection, or in a process of
the Hub that draws on such a device. `Hub.scope_of_device` gives the connection a `TryOutScope` when it comes in, whatever it declares or says about itself; the process gets one from whoever
starts it (hub/apphost.py `AppHost`). The rule is the one a draft has everywhere (hub/deployplan.py `draft_may`): it does what it likes on its own devices, and reads everything else. Another
device is never called, by no method of any capability; a service of this computer and the Hub answer what is not of the permission class `control`: no answer in the owner's name, no message,
no host action, no install, nothing of the Hub's own control. What is refused is not offered to the app in the first place (hub/devbind.py).
"""
from hub import deployplan as P
from plugins import library

NODE_ALLOWED = {("sim.control", "inject"), ("display.scene", "snapshot")}
HUB_ALLOWED = {("hub", "info"), ("hub", "trace_since"), ("deploy", "drafts"), ("deploy", "draft_start")}


class Scope:
    def __init__(self, app, targets):
        """targets: a function that returns the names of the devices the app's draft has now."""
        self.app = app
        self.targets = targets

    @property
    def name(self):
        return "agent:" + self.app

    def check_hub(self, req):
        """None when a request to the Hub is allowed, else the error text."""
        cap, method, args = req["cap"], req["method"], req.get("args") or {}
        if (cap, method) not in HUB_ALLOWED:
            return "permission_denied: this credential cannot call %s.%s" % (cap, method)
        if cap == "deploy":
            if args.get("app") != self.app:
                return "permission_denied: this credential is for the app %s only" % self.app
            if method == "draft_start" and args.get("nodes") is not None:
                return "permission_denied: this credential can run the draft again, not change where it runs"
            if method == "draft_start" and args.get("replace"):
                return "permission_denied: this credential cannot replace what another app uses"
        return None

    def check_node(self, node, kind, method):
        """`node`: what the request is for, with its `name` and its `board`."""
        if node.name not in self.targets():
            return "permission_denied: %s is not a device of the draft of %s" % (node.name, self.app)
        if (kind, method) not in NODE_ALLOWED:
            return "permission_denied: this credential cannot call %s.%s" % (kind, method)
        return None

    def check_subscribe(self, node_name, kind):
        return None if node_name in self.targets() else "permission_denied: not a device of the draft of %s" % self.app

    def sees(self, ev):
        """Whether a trace event is about this app (its draft, its caller name, or one of its devices)."""
        if ev.get("app") == self.app or ev.get("caller") in ("draft:" + self.app, self.name):
            return True
        mine = self.targets()
        return ev.get("target") in mine or ev.get("name") in mine or ev.get("node") in mine


class TryOutScope:
    app = None                                   # not the scope of an agent's token (Hub.revoke_scopes)

    def __init__(self, who, owner, devices):
        """who: the name of what asks (a device, or the app's process in the Hub); owner: the app that is tried out; devices: a function that returns the names of its own devices."""
        self.who, self.owner, self.devices = who, owner, devices

    @property
    def name(self):
        return "try-out:" + self.who

    def offered(self, caps):
        """What the app may be bound to, out of these capabilities."""
        return P.draft_world(caps, self.devices())

    def _check(self, node_name, kind, calls, service):
        if node_name in self.devices() or P.draft_may(kind, calls, service):
            return None
        return "permission_denied: %s only tries %s out: it cannot use %s of %s" % (self.who, self.owner, ".".join([kind, *calls]), node_name)

    def check_hub(self, req):
        kind = "hub.control" if req["cap"] == "hub" else "hub." + req["cap"]
        if kind not in P.contract.load()["capabilities"]:
            return "permission_denied: %s cannot call %s" % (self.who, kind)
        return self._check("hub", kind, [req["method"]], True)

    def check_node(self, node, kind, method):
        return self._check(node.name, kind, [method], library.is_service(node.board))

    def check_subscribe(self, node_name, kind):
        return self._check(node_name, kind, [], False)

    def sees(self, ev):
        return False
