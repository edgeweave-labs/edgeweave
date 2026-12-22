"""Whether an app fits a model, and how a model is told to the vibe agent.

The answer is the one of `hub.deployplan.verdict` (the one rule for "can this app be put on this device"); what the Hub's host services lend is the pool the
verdict may borrow from, read here from the host models of the library. Pure functions except `models()` and `host_caps()`, which read the library."""
from hub import deployplan as P
from hub import msg
from plugins import library

HOST_CHIP = "host"                       # a service node: it has no screen of its own


def models():
    """Every model of a device: [{id, name, chip, screen, caps}] (the winning model of each id, valid, not a host service)."""
    out = []
    for e in library.list_models():
        if e["shadowed"] or not e["valid"] or e["chip"] == HOST_CHIP:
            continue
        try:
            _, data, _ = library.find_model(e["id"])
        except Exception:  # noqa: BLE001  a model that cannot be read is not offered
            continue
        out.append({"id": e["id"], "name": e["name"], "chip": e["chip"], "screen": e["screen"],
                    "caps": [c for c in data.get("capability") or [] if isinstance(c, dict)]})
    return sorted(out, key=lambda m: m["id"])


def host_caps():
    """What the Hub's services lend to an app: the capabilities of every host model, as the planner sees them."""
    out = []
    for e in library.list_models():
        if e["shadowed"] or not e["valid"] or e["chip"] != HOST_CHIP:
            continue
        try:
            _, data, _ = library.find_model(e["id"])
        except Exception:  # noqa: BLE001
            continue
        out += known({"id": e["id"], "caps": [c for c in data.get("capability") or [] if isinstance(c, dict)]})
    return out


def known(model, node=None):
    """The capabilities of a model as the planner sees them (on the node called `node`, default the model's id)."""
    node = node or model["id"]
    return [P.Known(0, node, model["id"], {"id": c["id"], "kind": c["kind"], "spec": c.get("spec") or {}, "data": [], "methods": []}, True)
            for c in model["caps"] if "id" in c and "kind" in c]


def fit(spec, model, host=(), lang=None):
    """(fits, why) for the app alone on a device of this model: `why` is the shortest missing part ('' when it fits), in `lang`."""
    with msg.using(lang):                    # the planner writes its reasons in the language that is current when it runs
        v = P.verdict(spec, model["id"], P.draft_world(known(model) + list(host), [model["id"]]))
    return v["fits"], ("" if v["fits"] else msg.say(v["reasons"][0], lang))


def describe(model, node):
    """One line about a device for the vibe agent: model name, node name, size, colors, refresh, touch."""
    scr = next((c for c in model["caps"] if c.get("kind") == "display.scene"), None)
    if scr is None:
        return "%s（節點名 %s）" % (model["name"], node)
    sp = scr.get("spec") or {}
    return "%s（節點名 %s）%s×%s、顏色 %s、%s刷新%s" % (
        model["name"], node, sp.get("width"), sp.get("height"), "／".join(sp.get("palette") or []),
        "慢速" if sp.get("refresh") == "slow" else "快速", "、觸控" if any(c.get("kind") == "input.touch" for c in model["caps"]) else "")
