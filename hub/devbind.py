"""hub.bind: the apps that run on a device use the capabilities of the pool (SPEC-METALIO 4.1-2, 4.1-3). The Hub is the one owner of the binding and of the per-app permission check.

What the device's system layer does: when an app starts and the Hub is reachable it hands the app's `needs`, the app's identity (id, version, contract version), the permissions its owner chose
for the app and the list of the providers the device has itself (`own`) to `hub.bind.bind`. The answer says, for every need, what it is bound to: the rule is hub/binding.py (the one the apps that
run on the Hub use too) with one more line: the device's own providers come first. Then the device calls and subscribes directly (RPC with the app's identity, SUBSCRIBE); there is no second path.
A need whose kind is not in this Hub's contract (newer firmware, older Hub) is `bad_need`, unless it is optional: then it is bound to nothing, the reply's reasons and message say so, and the bind
is judged by the needs the Hub does know.

What the Hub keeps, per node, in memory only: the app that is bound now (a device has one foreground app) and the permissions the device reported for it. They are facts the device reports, the way the
record of installed apps is (hub/appinstall.py): the owner answers on the device (the question page, `設定` > `App`), the answer is stored there, and every bind carries the current answers. A restarted Hub
knows nothing until the devices bind again, which they do as soon as they are connected.

The check (`check`) is the Hub's per-app permission point. The permission category of the capability decides the class: `control` is `control` ("控制其他裝置") and `network` is `net`; reading data needs no
answer of the owner (the node-level policy of the Hub still applies, as for every node). `auto` passes, `deny` answers `denied:`, `ask` answers `ask:` (the device shows its question page and restarts the app after
the answer, so the next bind carries it). A request of a node that has no bound app, or of another app than the bound one, is `not_bound:`.
"""
from hub import binding
from hub import deployplan as P
from hub import msg, perms
from hub.directory import CapRef, match_where
from link import message as M

CLASSES = ("net", "notify", "control", "overlay", "mic")
MODES = ("auto", "ask", "deny")


def app_permission_error(contract, mode, app_id, category):
    """The Hub's one per-app permission decision: None when the owner's answer for the app is `auto`; else the reason, written as the error of a reply
    (`denied:` or `ask:`). `mode` is the answer the device reports (hub.bind carries it for every app, a borrowed-network request carries it in its proof,
    docs/reference/borrow-http.md); the callers only differ in where they get it from and what they do with the reason."""
    if mode == "auto":
        return None
    label = contract["permissions"][category]
    if mode == "deny":
        return "denied: the owner did not allow %s to use \"%s\"" % (app_id, label)
    return "ask: %s has to be allowed first (\"%s\"); the device asks its owner" % (app_id, label)


def lend_decision(hub, subject, category, kind, action, mode, app_id, at=None, key=None, owner_decision=False, replaces=None):
    """The ONE filter point of what the Hub lends to an app of a device: every use of a lent capability (an RPC of a bound app, a borrowed-network request) is decided here, so the rule of the lender
    (the next stage: which capability is lent, to whom, to how many at once) is added in one place for all of them. Today: the Hub's own policy for the category (hub/perms.py; in its mode
    `ask` the answer on the device is the owner's yes, and a class the device never asks about is not lent), then the answer of the borrowing device's owner for the app (`mode`, see app_permission_error).
    A method that is the owner's decision needs the owner's list first (`at`, `key`, `owner_decision`: hub/perms.py): the answer on the device cannot stand in for it; `replaces` (hub/perms.py `Policy.replaces`) is refused the same way. Returns None, or the reason as the error of a reply. Leaves one `perm` trace event."""
    who = perms.device_app(subject, category, at, key)
    allowed, why = hub.policy.decide(category, who, owner_decision, replaces)
    if allowed:
        err = app_permission_error(hub.c, mode, app_id, category)
    elif why in perms.REASONS:
        err, mode = perms.why_refused(hub.c["permissions"][category], category, why, who, replaces), why
    else:
        err = "denied: the Hub does not lend \"%s\"" % hub.c["permissions"][category]
    hub.trace.emit("perm", subject=subject, category=category, cap=kind, action=action, target="hub", mode=mode, decision="allow" if err is None else "deny")
    return err


class Bound:
    """The app a node has bound now."""

    def __init__(self, app, perms, node):
        self.id, self.version, self.contract_version = app["id"], app["version"], app["contract_version"]
        self.perms = perms
        self.node = node

    def subject(self):
        return "app:%s@%s" % (self.id, self.node)


class DeviceBinder:
    kind = "hub.bind"
    bindable = False                       # the Hub lends hub.apps to apps; this one is for the device's system layer

    def __init__(self, hub, control):
        self.hub, self.control = hub, control
        self.c = hub.c
        self.ck = hub.ck
        self.bound = {}                    # node_id -> Bound
        self.own_hooks = []                # called with (node name, [{id, kind}]) when a device tells what its system layer provides
        hub.devbind = self
        hub.node_down_hooks.append(self.node_down)

    # ------------------------------------------------------------------ what the Hub lends

    def provided(self):
        """The capabilities the Hub itself offers to apps, as pool entries (node `hub`): the extensions that say they are bindable (hub.apps)."""
        hub = self.hub
        out = []
        for cap_id, ext in sorted(self.control.extensions.items()):
            kind = getattr(ext, "kind", None)
            if not getattr(ext, "bindable", False) or kind not in self.c["capabilities"]:
                continue
            out.append(CapRef(hub.hub_id, "hub", "hub", {"id": cap_id, "kind": kind, "spec": {}, "data": {}, "methods": sorted(self.c["capabilities"][kind]["methods"])}))
        return out

    def kind_of(self, node_id, cap_id):
        """The kind of a capability a request names (the Hub's own extension or a node's declaration); None when there is no such capability."""
        hub = self.hub
        if node_id == hub.hub_id:
            if cap_id == "hub":
                return "hub.control"
            ext = self.control.extensions.get(cap_id)
            kind = getattr(ext, "kind", None) or "hub." + cap_id
            return kind if ext is not None and kind in self.c["capabilities"] else None
        rec = hub.registry.get(node_id)
        d = next((d for d in rec.caps if d["id"] == cap_id), None) if rec is not None else None
        return d["kind"] if d else None

    # ------------------------------------------------------------------ the check

    def check(self, ep, app, category, kind, method, owner_decision=False, replaces=None):
        """None when the bound app of this node may do it; else the reason, written as the error of the reply (`denied:`, `ask:`, `not_bound:`)."""
        b = self.bound.get(ep.node_id)
        if b is None or (app is not None and app["id"] != b.id):
            self.hub.trace.emit("perm", subject="app:%s@%s" % (app["id"] if app else "?", ep.name), category=category, cap=kind, action=method, target="hub", mode="unbound", decision="deny")
            return "not_bound: %s has not bound this app (hub.bind first)" % ep.name
        cls = perms.DEVICE_CLASS.get(category)
        mode = b.perms.get(cls, "ask") if cls else "auto"
        return lend_decision(self.hub, b.subject(), category, kind, method, mode, b.id, at=(ep.name, b.id), key=ep.key_id, owner_decision=owner_decision, replaces=replaces)

    # ------------------------------------------------------------------ node lifecycle

    def node_down(self, ep):
        self.bound.pop(ep.node_id, None)

    def _drop_subs(self, node_id):
        """The data subscriptions a node made for the app it had bound: gone with the app (the device unsubscribes as well; this keeps a crashed one from leaking)."""
        for key in [k for k in self.hub.broker.subs if k[0] == node_id and k[1] != self.hub.hub_id]:
            self.hub.broker.unsubscribe(*key)

    # ------------------------------------------------------------------ RPC entry (hub.control's extensions hand requests here)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.bind"]["methods"].get(req["method"])
        err, args = None, {}
        if req["cap"] != "bind":
            err = "no_such_capability: the Hub's capability for binding is called bind, not %s" % req["cap"]
        elif mdef is None:
            err = "no_such_method: hub.bind has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:                    # presenting an app is how the owner's answers reach the Hub, so mode ask does not stop it: every use of what is bound is checked by itself
            err = h.permission_error(ep, "read", "hub.bind", req["method"], quiet=True, subject=perms.Subject(perms.DEVICE_APP, ep.name, answered=True))
        if err is not None:
            h._send_reply(ep, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        try:
            result = getattr(self, "m_" + req["method"])(ep, args)
        except Exception as e:  # noqa: BLE001  a request that the rule cannot take must not take the Hub down
            h._send_reply(ep, req["id"], h.hub_id, False, error=msg.internal(e))
            return M.ACK_ACCEPTED
        h._send_reply(ep, req["id"], h.hub_id, True, result)
        return M.ACK_ACCEPTED

    # ------------------------------------------------------------------ methods

    @staticmethod
    def _offered(ep, caps):
        """The part of `caps` the app of this device may have: all of it, unless the device only tries an app out (hub/scope.py)."""
        scope = getattr(ep, "scope", None)
        return scope.offered(caps) if scope is not None else caps

    def _candidates(self, ep, own_kinds, need):
        """Everything this node's app may be bound to for a need: the pool except this node's declarations, the node's own providers, and what the Hub lends."""
        h = self.hub
        found = [c for c in h.directory.query(need["kind"], need["where"]) if c.node_id != ep.node_id]
        rec = h.registry.get(ep.node_id)
        mine = {c.id: c for c in h.directory.query(need["kind"], need["where"], node=ep.node_id)}
        for cid, kind in own_kinds.items():
            if kind != need["kind"]:
                continue
            ref = mine.get(cid)
            if ref is None:
                if not match_where({}, need["where"]):
                    continue
                ref = binding.own_refs(ep.node_id, ep.name, rec.board if rec else "", [{"id": cid, "kind": kind}])[0]
            found.append(ref)
        found += [p for p in self.provided() if p.kind == need["kind"] and match_where(p.spec, need["where"])]
        return binding.order(self._offered(ep, found), prefer=ep.node_id)

    def _world(self, ep, own_kinds):
        """What the one rule (hub/deployplan.py `verdict`) is asked about at a launch: every capability the directory knows, what this device reports as its own and does not declare
        (the providers of its system layer), and what the Hub itself lends to apps."""
        h = self.hub
        world = [P.known_of(c) for c in h.directory.query()]
        declared = {c.id for c in world if c.node_id == ep.node_id}
        rec = h.registry.get(ep.node_id)
        world += [P.known_of(c) for c in binding.own_refs(ep.node_id, ep.name, rec.board if rec else "", [{"id": k, "kind": v} for k, v in own_kinds.items() if k not in declared])]
        return self._offered(ep, world + [P.known_of(p) for p in self.provided()])

    def m_bind(self, ep, a):
        h = self.hub
        app = a["app"]
        own_kinds = {c["id"]: c["kind"] for c in a["own"]}
        for hook in self.own_hooks:
            hook(ep.name, [{"id": k, "kind": v} for k, v in own_kinds.items()])
        perms = {k: v for k, v in (a.get("perms") or {}).items() if k in CLASSES and v in MODES}
        out, known, skipped = [], [], []
        for need in a["needs"]:
            if need["count"] not in ("one", "all"):
                return {"ok": False, "code": "bad_need", "message": "need %s: count is one or all" % need["name"], "reasons": [need["name"]],
                        "rev": h.directory.rev, "bindings": []}
            if need["kind"] not in self.c["capabilities"]:
                if not need["optional"]:
                    return {"ok": False, "code": "bad_need", "message": "need %s: the kind %s is not in this Hub's contract" % (need["name"], need["kind"]), "reasons": [need["name"]],
                            "rev": h.directory.rev, "bindings": []}
                # A kind from newer firmware that this Hub does not know yet: an optional need binds to nothing and the app still starts.
                skipped.append("need %s: this Hub does not know the kind %s yet, so it is left unbound" % (need["name"], need["kind"]))
                h.trace.emit("bind", node_id=ep.node_id, app="%s@%s" % (app["id"], ep.name), need=need["name"], kind=need["kind"], count=need["count"], optional=need["optional"],
                             bound=[], unknown_kind=True)
                out.append({"name": need["name"], "caps": []})
                continue
            known.append(need)
            try:
                found = self._candidates(ep, own_kinds, need)
            except ValueError as e:
                return {"ok": False, "code": "bad_need", "message": "need %s: %s" % (need["name"], e), "reasons": [need["name"]], "rev": h.directory.rev, "bindings": []}
            chosen, multiple = binding.pick(found, need)
            h.trace.emit("bind", node_id=ep.node_id, app="%s@%s" % (app["id"], ep.name), need=need["name"], kind=need["kind"], count=need["count"], optional=need["optional"],
                         bound=["%s/%s" % (c.node_name, c.id) for c in chosen], multiple_candidates=multiple,
                         candidates=["%s/%s" % (c.node_name, c.id) for c in found] if multiple else None,
                         rule="own providers first, then the lowest node id" if multiple else None)
            out.append({"name": need["name"], "caps": [self._bound_cap(ep, c) for c in chosen]})
        if known:                                                       # only needs this Hub knows go to the rule; an unknown kind never reaches it (label, perm_of)
            v = P.verdict({"needs": {n["name"]: n for n in known}}, ep.name, self._world(ep, own_kinds))      # whether it binds is the rule's answer, the same one the store gave
            if not v["fits"]:
                return {"ok": False, "code": "unbound", "message": "the app cannot be bound here: %s" % "; ".join(v["reasons"]), "reasons": v["reasons"] + skipped, "rev": h.directory.rev, "bindings": out}
        self._drop_subs(ep.node_id)                                  # the new app replaces whatever the node had bound
        self.bound[ep.node_id] = Bound(app, perms, ep.name)
        h.trace.emit("app_bound", node_id=ep.node_id, node=ep.name, app=app["id"], version=app["version"], contract_version=app["contract_version"], perms=perms)
        return {"ok": True, "code": None, "message": "bound" if not skipped else "bound; " + "; ".join(skipped), "reasons": skipped, "rev": h.directory.rev, "bindings": out}

    @staticmethod
    def _bound_cap(ep, c):
        own = c.node_id == ep.node_id
        return {"node": c.node_name, "node_id": c.node_id, "id": c.id, "kind": c.kind, "spec": {} if own else c.spec, "data": {} if own else dict(c.data),
                "methods": [] if own else list(c.methods), "own": own}

    def m_release(self, ep, a):
        b = self.bound.get(ep.node_id)
        if b is not None and b.id == a["app"]["id"]:
            del self.bound[ep.node_id]
            self._drop_subs(ep.node_id)
            self.hub.trace.emit("app_released", node_id=ep.node_id, node=ep.name, app=b.id)
        return {"ok": True}
