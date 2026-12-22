"""What a connection may do that has less than full access: the agent of vibe mode (`Scope`) and a try-out device (`TryOutScope`).

The Hub accepts its main token (full access) or a scoped token minted for one app (`hub.deploy.draft_token`, kept in memory, gone when the Hub restarts).
An endpoint that came in with a scoped token has `ep.scope`, and the Hub asks the scope at the places where it routes a request (`Hub._rpc_request`,
`Hub.subscribe`) and where it hands out events (`HubControl.m_trace_since`). Everything not listed is refused, and the refusal is in the trace:

- a request to a node: only `sim.control.inject` (buttons, sensor values) and `display.scene.snapshot` (reading a screen back), and only on a device
  that is a target of the app's own draft *at the time of the call*;
- a request to the Hub: `hub.control.info`, `hub.control.trace_since` (the events of the app only), `hub.deploy.drafts` and `hub.deploy.draft_start`
  without `nodes` (run my draft again), both for the app of the scope;
- the directory (names and capabilities: what the agent saw in its own Hub before) and the data of its draft devices.

A try-out device (plugins/tryout.py: a device with an owner) runs an app nobody has installed yet, as a real device would: the app asks the Hub by itself, over the device's
own connection. `Hub.scope_of_device` gives that connection a `TryOutScope` when it comes in, whatever it declares or says about itself. The rule is the one a draft has everywhere
(hub/deployplan.py `draft_world`): it reads real services and acts on nothing real. A capability of the permission class `control` that is not on the device itself is not offered to the
app (hub/devbind.py) and is refused when it is asked for all the same: no answer in the owner's name, no message, no host action, no other device, no install, nothing of the Hub's own control.
"""
from hub import deployplan as P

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

    def check_node(self, node_name, kind, method):
        if node_name not in self.targets():
            return "permission_denied: %s is not a device of the draft of %s" % (node_name, self.app)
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

    def __init__(self, device, owner):
        self.device, self.owner = device, owner

    @property
    def name(self):
        return "try-out:" + self.device

    def offered(self, caps):
        """What the device's app may be bound to, out of these capabilities."""
        return P.draft_world(caps, [self.device])

    def _acts(self, node_name, kind, what):
        if node_name == self.device or P.perm_of(kind) != "control":
            return None
        return "permission_denied: %s only tries %s out: it cannot call %s of %s" % (self.device, self.owner, what, node_name)

    def check_hub(self, req):
        kind = "hub.control" if req["cap"] == "hub" else "hub." + req["cap"]
        if kind not in P.contract.load()["capabilities"]:
            return "permission_denied: %s cannot call %s" % (self.device, kind)
        return self._acts("hub", kind, "%s.%s" % (kind, req["method"]))

    def check_node(self, node_name, kind, method):
        return self._acts(node_name, kind, "%s.%s" % (kind, method))

    def check_subscribe(self, node_name, kind):
        return self._acts(node_name, kind, kind)

    def sees(self, ev):
        return False
