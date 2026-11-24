"""The rule of binding: which capabilities of the pool an app's needs are bound to (SPEC-METALIO 4.1-2). The Hub owns it, once.

Both ends use this one function: an app that runs on the Hub (hub/apphost.py `AppHost.bind`) and an app that runs on a device (hub/devbind.py, asked by the device's system layer through `hub.bind`).
The rule:
- the candidates of a need are the capabilities of the pool (the nodes' declarations; for a device app also what the Hub itself lends, `hub.apps`) of that kind whose spec matches `where`;
- the nodes are tried in node id order, the capabilities of one node in id order;
- an app that runs on a node prefers that node's own providers: they come first (`prefer`);
- `count = "one"` takes the first, `count = "all"` takes every candidate (the same words on both ends).
A deployment may narrow the candidates before the choice (`select`: the production Hub binds only to the devices that are online).
"""
from hub.directory import CapRef


def order(found, prefer=None):
    """The candidates in binding order: the preferred node first (when the app runs on a node), then by node id and capability id."""
    return sorted(found, key=lambda c: (c.node_id != prefer, c.node_id, c.id))


def pick(found, need):
    """(chosen, multiple): `found` is already in binding order. `multiple` says that a `one` need had several candidates (the rule that chose is worth a trace line)."""
    chosen = found if need["count"] == "all" else found[:1]
    return chosen, need["count"] == "one" and len(found) > 1


def own_refs(node_id, node_name, board, caps):
    """The providers the node's system layer lends to its own apps and does not declare to the Hub (`caps`: [{id, kind}]): they have no spec and no data points the Hub knows."""
    return [CapRef(node_id, node_name, board, {"id": c["id"], "kind": c["kind"], "spec": {}, "data": {}, "methods": []}) for c in caps]
