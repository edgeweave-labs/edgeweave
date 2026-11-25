"""A narrow credential: what the agent of vibe mode may do in the live Hub.

The Hub accepts its main token (full access) or a scoped token minted for one app (`hub.deploy.draft_token`, kept in memory, gone when the Hub restarts).
An endpoint that came in with a scoped token has `ep.scope`, and the Hub asks the scope at the places where it routes a request (`Hub._rpc_request`,
`Hub.subscribe`) and where it hands out events (`HubControl.m_trace_since`). Everything not listed is refused, and the refusal is in the trace:

- a request to a node: only `sim.control.inject` (buttons, sensor values) and `display.scene.snapshot` (reading a screen back), and only on a device
  that is a target of the app's own draft *at the time of the call*;
- a request to the Hub: `hub.control.info`, `hub.control.trace_since` (the events of the app only), `hub.deploy.drafts` and `hub.deploy.draft_start`
  without `nodes` (run my draft again), both for the app of the scope;
- the directory (names and capabilities: what the agent saw in its own Hub before) and the data of its draft devices.
"""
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

    def check_subscribe(self, node_name):
        return None if node_name in self.targets() else "permission_denied: not a device of the draft of %s" % self.app

    def sees(self, ev):
        """Whether a trace event is about this app (its draft, its caller name, or one of its devices)."""
        if ev.get("app") == self.app or ev.get("caller") in ("draft:" + self.app, self.name):
            return True
        mine = self.targets()
        return ev.get("target") in mine or ev.get("name") in mine or ev.get("node") in mine
