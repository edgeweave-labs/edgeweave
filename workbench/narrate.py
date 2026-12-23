"""trace 事件 → 看得懂的一行。純函式：同樣的事件和同樣的背景資料，一定是同樣的句子。

回傳的項目：
  n, t, wall      序號、trace 秒數、牆上時間（epoch 秒）
  lvl             ok／info／warn／error
  main            True＝預設就顯示；False＝底層細節（要打開「顯示底層細節」才看得到）
  msg             一句白話（i18n.Tr：訊息代碼＋參數，還沒變成某個語言的字）
  text            msg 的英文（預設語言）；要別的語言用 render(item, lang)
  app, nodes      這件事跟哪個小專案、哪些裝置有關（給篩選用）
  rejected        被螢幕拒絕的畫面的編號（有的話，時間軸會附上輪廓圖）
  raw             原始事件（展開才看）
"""
import re

from i18n import Tr
from i18n import text as _text
from hub.perms import NAMED_APP, OTHER_KEY, OWNER_ONLY, OWNERS_TOOL
from workbench import labels

WB_NAME = "workbench"


class Ctx:
    """narrate 需要知道的背景：wall0，以及「某個節點的某個能力是什麼種類」。"""

    def __init__(self, wall0=0.0, cap_kind=None, cap_label=None, reject=None):
        self.wall0 = wall0
        self.cap_kind = cap_kind or (lambda node, cap: None)
        self.cap_label = cap_label or (lambda node, cap: None)
        self.reject = reject or (lambda hub_rpc: None)           # the reason of a refused picture when the scene is known (it names the colour)


def render(item, lang):
    """這個項目的一句話，用 lang 寫。"""
    return _text(item["msg"], lang)


def who(name):
    """事件裡的名字 → 要顯示的名字（字串或 Tr）、是不是 app。"""
    if not isinstance(name, str):
        return str(name), None
    if name.startswith("app:"):
        return name[4:], name[4:]
    if name == WB_NAME:
        return Tr("who.workbench"), None
    if name.startswith("cli-") or name == "demo-tool":
        return Tr("who.cli"), None
    return name, None


def _err_text(error):
    """'permission_denied: 權限…' → 只留冒號後面那句人話（Hub 寫的，原樣放）。"""
    if isinstance(error, str) and ": " in error and re.match(r"^[a-z_]+: ", error):
        return error.split(": ", 1)[1]
    return str(error)


REJECT_RE = re.compile(r"元素 #(\d+)：([a-z_]+)")


def reject_sentence(error, scene=None, spec=None):
    """C 端的 '元素 #2：out_of_bounds（超出螢幕邊界）'（渲染器自己寫的中文訊息）→ Tr：「Element 3 is outside the screen」。"""
    m = REJECT_RE.search(error or "")
    if not m:
        return _err_text(error)
    return labels.reject_tr(int(m.group(1)), m.group(2), scene, spec)


FULL_REJECT_RE = re.compile(r"元素 #(\d+)：([a-z_]+)（[^）]*）")


def plain_msg(msg):
    """app 自己寫的 log 裡如果夾著渲染器的原話（元素 #2：out_of_bounds（…）），換成和時間軸其他地方一致的說法（Tr）。"""
    msg = str(msg)
    parts, last = [], 0
    for m in FULL_REJECT_RE.finditer(msg):
        parts += [msg[last:m.start()], labels.reject_tr(int(m.group(1)), m.group(2))]
        last = m.end()
    if not parts:
        return msg
    return Tr("", parts=parts + [msg[last:]])


def _item(ev, ctx):
    return {"n": ev["n"], "t": ev["t"], "wall": ctx.wall0 + ev["t"], "lvl": "info", "main": True, "msg": None, "text": "",
            "app": ev.get("app"), "nodes": [], "rejected": None, "raw": ev}


def unread(ev, ctx):
    """The line of an event that could not be put into words: its name, and what it holds when the line is opened."""
    return dict(_item(ev, ctx), msg=str(ev["ev"]), text=str(ev["ev"]), main=False)


def narrate(ev, ctx):
    name = ev.get("name")
    e = ev["ev"]
    item = _item(ev, ctx)

    def put(msg, lvl="info", main=True, app=None, nodes=None):
        item.update(msg=msg, text=_text(msg, "en"), lvl=lvl, main=main)
        if app:
            item["app"] = app
        if nodes:
            item["nodes"] = [n for n in nodes if n]
        return item

    if e == "hub_listen":
        return put(Tr("tl.hub_listen"))
    if e == "hub_stop":
        return put(Tr("tl.hub_stop"), "warn")
    if e == "manifest":
        caps = [c["kind"] for c in ev.get("caps", [])]
        counts = {}
        for k in caps:
            counts[k] = counts.get(k, 0) + 1
        what = [labels.kind_tr(k) if n == 1 else Tr("tl.kind_count", kind=labels.kind_tr(k), n=n) for k, n in counts.items() if k != "sim.control"]
        n, _ = who(name)
        return put(Tr("tl.manifest_with", name=n, what=what) if what else Tr("tl.manifest", name=n), nodes=[name])
    if e == "node_down":
        return put(Tr("tl.node_down", name=who(name)[0]), "warn", nodes=[name])
    if e == "node_replaced":
        return put(Tr("tl.node_replaced", name=who(name)[0]), main=False, nodes=[name])
    if e == "link_up":
        return put(Tr("tl.link_up"), main=False)
    if e == "link_down":
        return put(Tr("tl.link_down", name=who(name)[0]), main=False, nodes=[name])
    if e == "link_rejected":
        return put(Tr("tl.link_rejected", reason=ev.get("reason", "")), "error")
    if e in ("cap_rejected",):
        return put(Tr("tl.cap_rejected", name=who(name)[0], cap=ev.get("cap"), reason=ev.get("reason")), "error", nodes=[name])
    if e in ("manifest_rejected", "rpc_rejected", "protocol_error"):
        return put(Tr("tl.msg_rejected", name=who(name)[0], reason=ev.get("reason") or ev.get("detail", "")), "error", nodes=[name])
    if e == "storage_error":
        return put(Tr("tl.storage_error", file=ev.get("file"), error=ev.get("error")), "error")
    if e == "directory":
        return put(Tr("tl.directory", rev=ev.get("rev")), main=False)
    if e in ("app_up", "app_down"):
        return put(Tr("tl.app_up" if e == "app_up" else "tl.app_down", name=who(name)[0]), main=False, app=who(name)[1])
    if e == "owner_device_other":
        return put(Tr("tl.owner_device_other", node=name) if ev.get("problem") is None else Tr("tl.owner_device_problem", node=name, problem=ev["problem"]), "warn", nodes=[name])
    if e == "device_paired":
        return put(Tr("tl.device_paired", node=ev.get("node")), nodes=[ev.get("node")])
    if e in ("device_renamed", "device_removed", "device_restored"):
        if e == "device_renamed":
            msg = Tr("tl.device_renamed", node=ev.get("node"), label=ev.get("label")) if ev.get("label") else Tr("tl.device_renamed_reset", node=ev.get("node"))
        else:
            msg = Tr("tl." + e, node=ev.get("node"))
        return put(msg, nodes=[ev.get("node")])

    app = ev.get("app")
    if e == "bind":
        bound = ev.get("bound") or []
        extra = Tr("tl.bind_multi") if ev.get("multiple_candidates") else ""
        if bound:
            nodes = sorted({b.split("/")[0] for b in bound})
            return put(Tr("tl.bind", app=app, need=ev.get("need"), bound=", ".join(bound), extra=extra), nodes=nodes)
        return put(Tr("tl.bind_none", app=app, need=ev.get("need"), extra=Tr("tl.bind_optional") if ev.get("optional") else ""),
                   "info" if ev.get("optional") else "warn")
    if e == "bind_failed":
        return put(Tr("tl.bind_failed", app=app, need=ev.get("need"), kind=labels.kind_tr(ev.get("kind"))), "error")
    if e == "app_start":
        return put(Tr("tl.app_start", app=app), "ok")
    if e == "app_exit":
        code = ev.get("code")
        if code in (0, None):
            return put(Tr("tl.app_exit", app=app), "info")
        tail = ev.get("stderr") or []
        return put(Tr("tl.app_crash", app=app, code=code, tail=": " + tail[-1] if tail else ""), "error")
    if e == "app_log":
        return put(Tr("tl.app_log", app=app, msg=plain_msg(ev.get("msg"))), "info")
    if e == "app_error":
        where = ev.get("where")
        return put(Tr("tl.app_error", app=app, where=Tr("tl.where." + where if where in ("load", "start", "hub", "stop") else "tl.where.other"),
                      msg=plain_msg(ev.get("msg"))), "error")
    if e == "app_cap_lost":
        return put(Tr("tl.cap_lost", app=app, cap=ev.get("cap")), "warn", nodes=[str(ev.get("cap", "")).split("/")[0]])
    if e == "app_control":
        act = ev.get("action") if ev.get("action") in ("start", "stop", "restart") else "restart"
        manual = str(ev.get("reason", "")).startswith("手動")           # Hub 寫的原因文字
        return put(Tr(("tl.control_you." if manual else "tl.control_auto.") + act, app=app, reason=ev.get("reason", "")), "info", main=manual)
    if e == "app_reload":
        return put(Tr("tl.app_reload", app=app, files=", ".join(ev.get("files") or [])), "info")
    if e == "watch":
        return put(Tr("tl.watch_on" if ev.get("on") else "tl.watch_off"), "info")

    if e == "publish":
        return _publish(ev, ctx, put)
    if e == "rpc_request":
        return _rpc_request(ev, put)
    if e == "rpc_reply":
        return _rpc_reply(ev, item, put, ctx)
    if e == "rpc_dropped":
        caller, app = who(ev.get("caller"))
        return put(Tr("tl.rpc_dropped", caller=caller, target=who(ev.get("target"))[0], method=ev.get("method")), main=False, app=app, nodes=[ev.get("target")])
    if e == "rpc_late":
        return put(Tr("tl.rpc_late", target=who(ev.get("target"))[0], caller=who(ev.get("caller"))[0], method=ev.get("method")), main=False, nodes=[ev.get("target")])
    if e == "perm":
        allow = ev.get("decision") == "allow"
        why = {OWNER_ONLY: "tl.perm_owner", NAMED_APP: "tl.perm_named", OTHER_KEY: "tl.perm_other_key", OWNERS_TOOL: "tl.perm_owners_tool"}.get(ev.get("mode"))
        if why is not None:
            return put(Tr(why, who=who(ev.get("subject"))[0], cap=ev.get("cap"), action=ev.get("action")), "error")
        return put(Tr("tl.perm_allow", who=who(ev.get("subject"))[0], category=ev.get("category")) if allow else
                   Tr("tl.perm_deny", who=who(ev.get("subject"))[0], category=ev.get("category"), mode=ev.get("mode")),
                   "info" if allow else "error", main=not allow)
    if e in ("subscribe", "unsubscribe", "deliver"):
        bad = ev.get("status") not in (None, "ACCEPTED")
        return put(Tr("tl.sub." + e, name=who(name)[0], source=ev.get("source", ""), bad=Tr("tl.sub_refused", why=ev.get("why", "")) if bad else ""),
                   "error" if bad else "info", main=bad, nodes=[name])
    return put(str(e), main=False)


def _publish(ev, ctx, put):
    name = ev.get("name")
    node = who(name)[0]
    if ev.get("status") not in (None, "ACCEPTED"):
        return put(Tr("tl.publish_rejected", node=node, why=ev.get("why", "")), "error", nodes=[name])
    kind = ctx.cap_kind(name, ev.get("cap"))
    val = ev.get("value")
    if kind == "input.button":
        label = ctx.cap_label(name, ev.get("cap")) or ev.get("cap")
        if val == "click":
            return put(Tr("tl.btn_click", node=node, label=label), "info", nodes=[name])
        if val == "long":
            return put(Tr("tl.btn_long", node=node, label=label), "info", nodes=[name])
        return put(Tr("tl.btn_down" if val == "down" else "tl.btn_up", node=node, label=label), "info", main=False, nodes=[name])
    if kind == "input.touch" and isinstance(val, dict):
        k = val.get("kind")
        what = Tr("tl.touch." + k) if k in ("tap", "down", "move", "up") else str(k)
        return put(Tr("tl.touch", node=node, what=what, x=val.get("x"), y=val.get("y")), "info", main=k == "tap", nodes=[name])
    if kind in labels.SENSORS:
        data = ev.get("data", "value")
        unit = {("sense.temperature", "value"): "°C", ("sense.humidity", "value"): "%",
                ("sense.battery", "value"): "%", ("sense.battery", "voltage"): "mV"}.get((kind, data), "")
        what = Tr("sensor.battery_voltage") if data == "voltage" else Tr("sensor." + kind)
        return put(Tr("tl.sensor", node=node, what=what, value=_num(val), unit=unit), "info", nodes=[name])
    return put(Tr("tl.publish_other", node=node, data=ev.get("data", "")), "info", main=False, nodes=[name])


def _num(v):
    return ("%.1f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def _rpc_request(ev, put):
    caller, app = who(ev.get("caller"))
    target = ev.get("target")
    method = ev.get("method")
    if ev.get("status") == "failed":
        return put(Tr("tl.rpc_failed", caller=caller, target=who(target)[0], method=method, why=_err_text(ev.get("error"))), "error",
                   app=app, nodes=[target])
    if method == "show":
        n = len((ev.get("args") or {}).get("scene", {}).get("elements", []))
        return put(Tr("tl.rpc_show", caller=caller, target=who(target)[0], n=n), main=False, app=app, nodes=[target])
    if method == "inject":
        return put(Tr("tl.rpc_inject", caller=caller, target=who(target)[0], cap=(ev.get("args") or {}).get("cap")), main=False, app=app,
                   nodes=[target])
    return put(Tr("tl.rpc_call", caller=caller, target=who(target)[0], method=method), main=False, app=app, nodes=[target])


def _rpc_reply(ev, item, put, ctx):
    caller, app = who(ev.get("caller"))
    target = ev.get("target")
    method = ev.get("method")
    tname = who(target)[0]
    if not ev.get("ok"):
        return put(Tr("tl.rpc_failed", caller=caller, target=tname, method=method, why=_err_text(ev.get("error"))), "error",
                   app=app, nodes=[target])
    res = ev.get("result") or {}
    if method == "show":
        if res.get("ok"):
            return put(Tr("tl.show_ok", caller=caller, target=tname), "ok", app=app, nodes=[target])
        item["rejected"] = ev.get("hub_rpc")
        return put(Tr("tl.show_rejected", caller=caller, target=tname, why=ctx.reject(ev.get("hub_rpc")) or reject_sentence(res.get("error"))), "error", app=app, nodes=[target])
    if method == "inject" and not res.get("ok", True):
        return put(Tr("tl.inject_failed", target=tname, why=res.get("error")), "error", app=app, nodes=[target])
    return put(Tr("tl.rpc_reply", target=tname, method=method), "info", main=False, app=app, nodes=[target])
