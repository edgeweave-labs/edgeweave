"""Planning an install: which capabilities the app's `needs` bind to, which devices fit, which capabilities it takes over and which
permission categories it uses. Pure functions, no I/O.

Binding rules (the live Hub and the simulation check share this one copy, so "binds in the check, does not bind when installed" cannot happen):
- A need with count = all binds only to capabilities on the devices of this install (it never takes the screen of another device).
- A need with count = one prefers the install devices' own; only when they have none does it look in the pool for another provider
  (a host service, another device's thermometer).
- `verdict` is the one rule for "can this app be put on this device" (the device store's `fit` and the launch of an app on a device ask it; the workbench's check asks its two parts, `node_fit` and `missing_needs`, which are all it is made of): the device's own
  capabilities with `where`, what the pool can lend, what the device's system layer provides (only a device that has one: a contract kind marked `local`, asked for without a condition; a compile-gated one only when the device declares it) and the device's free room.
- An output ("control") capability of a device (screen, LED, buzzer, sleep control) belongs to one app at a time; readers do not take over.
"""
import contract
import i18n
from hub import msg
from hub.directory import CapRef, match_where, view_only
from plugins import library

REAL_KINDS = {"device"}
DEVICE_KINDS = ("sim", "fw-host", "device", "service", "unknown")

# Compile-gated kinds (the SDK's firmware/ew_system/CAPGATE.toml, docs/design/capability-gating.md):
# a board that does not declare one does not compile its provider, so the device's system layer
# cannot stand in for it. A board pack test pins this set to CAPGATE.toml's keys, so a new gated
# kind added by the SDK cannot silently slip past this gate. Local kinds NOT listed here
# (sys.apps and the rest) are always compiled: for them the old rule stands.
GATED_KINDS = frozenset({"sys.overlay", "sys.inspect", "sys.capture", "sense.motion",
                         "audio.mic", "audio.speaker", "camera.still"})


def label(kind):
    """The name of a capability kind in the current language (a plugin's own kind writes its `label` in its contract.toml)."""
    lang = msg.current()
    text = i18n.t("kind." + kind, lang)
    if text != "kind." + kind:
        words = text.split()
        if lang == "en" and words and words[0].istitle() and words[0] not in ("Home", "AI"):
            text = text[0].lower() + text[1:]          # inside a sentence: "no screen", not "no Screen"
        return text
    return contract.load()["capabilities"].get(kind, {}).get("label") or kind


def label_tr(kind):
    """The name of a capability kind as a message that is put into words later (for results that are cached): a catalog entry when there is one."""
    import i18n as _i
    return _i.Tr("kind." + kind) if _i.t("kind." + kind) != "kind." + kind else label(kind)


def kind_label(kind):
    """What a device kind is called (sim, fw-host, device, service, unknown), in the current language."""
    return msg.M("kindlabel." + kind)


def perm_of(kind):
    return contract.load()["capabilities"][kind]["permission"]


def perm_labels():
    return {p: msg.M("perm." + p) for p in contract.load()["permissions"]}


def perms_used(spec):
    """The permission categories this app uses (in the contract's order). Every capability kind in `needs` belongs to one."""
    c = contract.load()
    used = {c["capabilities"][n["kind"]]["permission"] for n in spec["needs"].values()}
    return [p for p in c["permissions"] if p in used]


def contract_gap(need, have, device=None):
    """The one rule for `requires_contract` in app.toml (the lowest contract_version the app works with, as in plugin.toml): None when `have` is enough, else the sentence that
    names both versions and says what has to be updated (a msg.T message). `have` is the Hub's version, or with `device` (its name) the version that device declared."""
    if need <= have:
        return None
    if device is None:
        return msg.T("plan.contract_hub", need=need, have=have)
    return msg.T("plan.contract_device", need=need, have=have, node=device)


def describe_where(where):
    parts = []
    for field, cond in (where or {}).items():
        if isinstance(cond, dict):
            for op, arg in cond.items():
                parts.append({"min": "%s >= %s", "max": "%s <= %s", "has": "%s has %s"}.get(op, "%s %s %s") % (field, arg))
        else:
            parts.append("%s = %s" % (field, cond))
    return ", ".join(parts)


class Known:
    """A capability (it may be on a device that is offline or asleep). The fields of directory.CapRef, plus `online`."""

    def __new__(cls, node_id, node_name, board, decl, online):
        ref = CapRef(node_id, node_name, board, decl)
        ref.online = online
        return ref


def has_system_layer(have):
    """Whether a device runs apps itself, in a system layer of its own. `have`: the kinds it declared to the Hub or reported as its own. A system layer takes apps
    (`sys.install`) and gives them a place to run (`sys.app`); a device that says neither has none, whatever the contract marks `local`."""
    return "sys.install" in have or "sys.app" in have


def is_local(kind):
    """A contract kind marked `local`: a device's system layer provides it to the apps on that device; it is not routed through the pool."""
    return bool(contract.load()["capabilities"].get(kind, {}).get("local"))


def system_provides(need, have=()):
    """True when the device's own system layer can be counted on for this need: the device has one (`has_system_layer`), and the kind is marked `local` in the contract
    (not routed through the pool, not declared to the Hub) and asked for without a `where`. The Hub knows no spec of a system-layer provider, so a condition on one cannot be judged and is not met.
    `have`: the kinds this device is known to provide (its declaration and what it reported); a compile-gated kind
    the device does not declare was never compiled into it, so the system layer cannot stand in for it."""
    if need["where"] or not is_local(need["kind"]) or not has_system_layer(have):
        return False
    return need["kind"] not in GATED_KINDS or need["kind"] in have


def system_needs(spec, targets, caps, lent):
    """The required needs (names) that only the system layer of a device meets: kinds marked `local` that none of `targets` declares and no service can lend (`lent`: the
    kinds the services of the model library declare, plugins/library.py `service_kinds`; the answer must not depend on which service happens to be running).
    An app with one runs on the device itself (hub/appinstall.py), never as a process of the Hub: nothing there can stand in for the device's title row or its keys."""
    return [i["name"] for i in plan(spec, targets, caps) if not i["optional"] and not i["bound"] and not i["why"] and is_local(i["kind"]) and i["kind"] not in lent]


def draft_may(kind, calls, service):
    """The one rule for what an app that is only tried out gets of anything that is not its own device: it reads.
    - Of another device: what it publishes. No call at all (`calls`: what would be called, or what the capability can be asked). Which calls of a device change it is written nowhere: the
      permission class says what a capability is for, and `input.touch`, a `read`, has one that turns the axes of the panel for good. So none is let through, and none has to be listed.
    - Of a service of this computer: what it publishes and answers, unless the class is `control` (a host action, a Home Assistant service, an answer in the owner's name)."""
    return perm_of(kind) != "control" and (service or not calls)


def draft_world(caps, nodes):
    """What a draft on these devices may bind: their own capabilities, and of the rest what `draft_may` lets through. A capability of another device that can be asked something is not
    in it: an app that got half of it would stop at the first call. The one rule for the question "does it fit" (verdict), the binding of the running draft and, at the Hub, each of its requests
    (hub/scope.py `TryOutScope`)."""
    own = set(nodes if not isinstance(nodes, str) else [nodes])
    return [c for c in caps if c.node_name in own or draft_may(c.kind, c.methods, library.is_service(c.board))]


def known_of(ref, online=True):
    """A Known from a directory.CapRef (what the Hub lends to apps and what the device reports as its own are CapRefs)."""
    return Known(ref.node_id, ref.node_name, ref.board, {"id": ref.id, "kind": ref.kind, "spec": ref.device_spec, "data": ref.data, "methods": ref.methods}, online)


def query(caps, kind, where):
    out = [c for c in caps if c.kind == kind and not view_only(c.kind, c.methods) and match_where(c.spec, where)]
    out.sort(key=lambda c: (c.node_id, c.id))
    return out


def select_caps(need, found, targets):
    """`found` is sorted by (node_id, id). See the binding rules at the top of the module."""
    on = [c for c in found if c.node_name in targets]
    if need["count"] == "all":
        return on
    return on or found


def plan(spec, targets, caps):
    """The capabilities each need binds to. caps: a list of Known. The install devices use what is known of them (asleep or offline counts), other devices only when online."""
    targets = set(targets)
    avail = [c for c in caps if c.node_name in targets or c.online]
    out = []
    for name, n in spec["needs"].items():
        try:
            found = query(avail, n["kind"], n["where"])
        except ValueError as e:
            out.append({"name": name, "kind": n["kind"], "count": n["count"], "optional": n["optional"], "bound": [],
                        "borrowed": [], "missing": True, "why": msg.M("plan.bad_where", err=e), "no_layer": False})
            continue
        chosen = select_caps(n, found, targets)
        if n["count"] == "one":
            chosen = chosen[:1]
        have = {c.kind for c in caps if c.node_name in targets}
        out.append({"name": name, "kind": n["kind"], "count": n["count"], "optional": n["optional"], "bound": chosen,
                    "borrowed": [c for c in chosen if c.node_name not in targets],
                    "missing": not chosen and not n["optional"] and not system_provides(n, have),
                    "why": None, "no_layer": wants_layer(n, have)})
    return out


def claims(pl):
    """The capabilities this plan takes over: [(device name, capability id, kind)]. Only the output ("control") capabilities of a device are exclusive: a service of this computer
    answers every app that calls it, so two apps may use the same one whatever its permission is."""
    seen, out = set(), []
    for item in pl:
        for c in item["bound"]:
            if perm_of(c.kind) == "control" and not library.is_service(c.board) and (c.node_name, c.id) not in seen:
                seen.add((c.node_name, c.id))
                out.append((c.node_name, c.id, c.kind))
    return out


def wants_layer(need, have):
    """The need is for something a system layer provides, and this device has none: what the reason of a refusal says."""
    return is_local(need["kind"]) and not has_system_layer(have)


def lack_text(need, mine_of_kind, have=()):
    lab = label(need["kind"])
    if any(view_only(c.kind, c.methods) for c in mine_of_kind):
        return msg.M("plan.view_only", what=lab)
    if mine_of_kind:
        return msg.M("plan.spec_mismatch", what=lab, need=describe_where(need["where"]) or "-")
    return msg.M("plan.no_system_layer" if wants_layer(need, have) else "plan.lacks", what=lab)


def node_fit(spec, node, caps):
    """Does this device fit the app? Returns (fits, [reasons it does not]).
    Every required need with count = all (a screen, say) must be on the device itself, and the device must be able to supply at least one need.
    A required need with count = one may be missing here: it is borrowed from the pool (not finding one is a problem of the whole Hub,
    reported by `missing`, not this device's fault)."""
    mine = [c for c in caps if c.node_name == node]
    have = {c.kind for c in mine}
    reasons, useful = [], False
    for n in spec["needs"].values():
        try:
            ok = query(mine, n["kind"], n["where"])
        except ValueError:
            ok = []
        if ok:
            useful = True
        elif system_provides(n, have):
            useful = True
        elif not n["optional"] and n["count"] == "all":
            reasons.append(lack_text(n, [c for c in mine if c.kind == n["kind"]], have))
    if not reasons and not useful:
        reasons.append(msg.M("plan.nothing_useful"))
    return not reasons, reasons


SPACE_FACTOR, SPACE_OVERHEAD = 2, 8192      # an install needs room for the package twice (staging, and the old version kept as .prev) and a little more


def storage_room(storage, package_bytes):
    """Whether each storage of a device has room for the package. `storage` is what the device reported ({"ready", "sd", "internal"}, each side {"present", "total_kb", "used_kb"}),
    None when the Hub has no report. Returns {"sd": {"ok", "free_kb"}, "internal": {...}}, or None when it cannot tell (no report, not measured yet, size not known): then nobody is refused here
    and the device's own check in sys.install.begin is the last word."""
    if not storage or storage.get("ready") is False or package_bytes is None:
        return None
    need = package_bytes * SPACE_FACTOR + SPACE_OVERHEAD
    out = {}
    for side in ("sd", "internal"):
        x = storage.get(side)
        if not x or x.get("present") is False:
            out[side] = {"ok": False, "free_kb": None}
        elif x.get("total_kb") is None:
            out[side] = {"ok": True, "free_kb": None}
        else:
            free = max(0, x["total_kb"] - (x.get("used_kb") or 0))
            out[side] = {"ok": free * 1024 >= need, "free_kb": free}
    return out


def verdict(spec, node, caps, extra=(), storage=None, package_bytes=None, device_contract=0):
    """The one rule: can this app be put on this device, and why not. Pure. The device store (`hub/appinstall.py`) and the launch (`hub/devbind.py`) ask it; the workbench's check (`hub/deploy.py`) calls `node_fit` and `missing_needs`, the two parts it is made of.
    `caps`: every capability the Hub knows (Known); `extra`: more of the pool that only this question has (what the Hub itself lends, what the device reports as its own);
    `storage`, `package_bytes`: the device's report and the package's size, for the room check (see storage_room).
    `device_contract`: the contract_version the device declared (0 when it declared nothing), for an app that says `requires_contract`: the app's code runs there, so the device's version counts.
    Returns {"fits", "reasons" (all of them), "lacks" (the reasons that are not about room: what the device or the pool does not have), "room"}."""
    world = list(caps) + list(extra)
    _, lacks = node_fit(spec, node, world)
    gap = contract_gap(spec.get("requires_contract", 0), device_contract, node)
    lacks = ([msg.say(gap)] if gap else []) + list(lacks)                  # first: an older contract is usually why the rest is missing
    for m in missing_needs(plan(spec, [node], world)):
        lacks.append(msg.M("check.missing", what=m["label"], why=m["reason"]))
    room = storage_room(storage, package_bytes)
    reasons = list(lacks)
    if room is not None and not any(r["ok"] for r in room.values()):
        reasons.append(msg.M("plan.no_room", need=-(-(package_bytes * SPACE_FACTOR + SPACE_OVERHEAD) // 1024)))
    return {"fits": not reasons, "reasons": reasons, "lacks": lacks, "room": room}


def missing_needs(pl):
    """Required needs with count = one that nothing in the whole Hub provides (for count = all the device must have it itself; node_fit says which device lacks it)."""
    out = []
    for item in pl:
        if item["missing"] and (item["count"] == "one" or item["why"]):
            out.append({"need": item["name"], "kind": item["kind"], "label": label(item["kind"]),
                        "reason": item["why"] or msg.M("plan.no_system_layer" if item.get("no_layer") else "plan.no_provider", what=label(item["kind"]))})
    return out


def without(targets, nodes):
    """The install list after these devices are taken off: (rest, unknown). `unknown` are the names that are not in the list (nothing is taken off then);
    `rest` keeps the order it had, and is empty when every device is gone."""
    targets, nodes = list(targets), list(nodes)
    unknown = [n for n in nodes if n not in targets]
    return [t for t in targets if t not in nodes], unknown


def cap_name(c):
    return "%s/%s" % (c.node_name, c.id)
