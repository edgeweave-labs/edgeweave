"""trace 事件 → 看得懂的一行。純函式：同樣的事件和同樣的背景資料，一定是同樣的句子。

回傳的項目：
  n, t, wall      序號、trace 秒數、牆上時間（epoch 秒）
  lvl             ok／info／warn／error
  main            True＝預設就顯示；False＝底層細節（要打開「顯示底層細節」才看得到）
  text            一句白話
  app, nodes      這件事跟哪個小專案、哪些裝置有關（給篩選用）
  rejected        被螢幕拒絕的畫面的編號（有的話，時間軸會附上輪廓圖）
  raw             原始事件（展開才看）
"""
import re

from workbench import labels

WB_NAME = "workbench"


class Ctx:
    """narrate 需要知道的背景：wall0，以及「某個節點的某個能力是什麼種類」。"""

    def __init__(self, wall0=0.0, cap_kind=None, cap_label=None):
        self.wall0 = wall0
        self.cap_kind = cap_kind or (lambda node, cap: None)
        self.cap_label = cap_label or (lambda node, cap: None)


def who(name):
    """事件裡的名字 → 要顯示的名字、是不是 app。"""
    if not isinstance(name, str):
        return str(name), None
    if name.startswith("app:"):
        return name[4:], name[4:]
    if name == WB_NAME:
        return "工作台", None
    if name.startswith("cli-") or name == "demo-tool":
        return "指令列", None
    return name, None


def _err_text(error):
    """'permission_denied: 權限…' → 只留冒號後面那句人話。"""
    if isinstance(error, str) and ": " in error and re.match(r"^[a-z_]+: ", error):
        return error.split(": ", 1)[1]
    return str(error)


REJECT_RE = re.compile(r"元素 #(\d+)：([a-z_]+)")


def reject_sentence(error):
    """C 端的 '元素 #2：out_of_bounds（超出螢幕邊界）' → '第 3 個元素超出螢幕邊界'。"""
    m = REJECT_RE.search(error or "")
    if not m:
        return _err_text(error)
    return "第 %d 個元素%s" % (int(m.group(1)) + 1, labels.rule_zh(m.group(2)))


FULL_REJECT_RE = re.compile(r"元素 #(\d+)：([a-z_]+)（[^）]*）")


def plain_msg(msg):
    """app 自己寫的 log 裡如果夾著渲染器的原話（元素 #2：out_of_bounds（…）），換成和時間軸其他地方一致的說法。"""
    return FULL_REJECT_RE.sub(lambda m: "第 %d 個元素%s" % (int(m.group(1)) + 1, labels.rule_zh(m.group(2))), str(msg))


def narrate(ev, ctx):
    name = ev.get("name")
    e = ev["ev"]
    item = {"n": ev["n"], "t": ev["t"], "wall": ctx.wall0 + ev["t"], "lvl": "info", "main": True, "text": "",
            "app": ev.get("app"), "nodes": [], "rejected": None, "raw": ev}

    def put(text, lvl="info", main=True, app=None, nodes=None):
        item.update(text=text, lvl=lvl, main=main)
        if app:
            item["app"] = app
        if nodes:
            item["nodes"] = [n for n in nodes if n]
        return item

    if e == "hub_listen":
        return put("Hub 啟動了")
    if e == "hub_stop":
        return put("Hub 結束了", "warn")
    if e == "manifest":
        caps = [c["kind"] for c in ev.get("caps", [])]
        counts = {}
        for k in caps:
            counts[k] = counts.get(k, 0) + 1
        what = "、".join(labels.kind_zh(k) + ("×%d" % n if n > 1 else "") for k, n in counts.items() if k != "sim.control")
        n, _ = who(name)
        return put("%s 上線了%s" % (n, "，有 " + what if what else ""), nodes=[name])
    if e == "node_down":
        return put("%s 離線了" % who(name)[0], "warn", nodes=[name])
    if e == "node_replaced":
        return put("%s 重新連線（舊連線作廢）" % who(name)[0], main=False, nodes=[name])
    if e == "link_up":
        return put("有裝置連上了 Hub", main=False)
    if e == "link_down":
        return put("%s 的連線結束了" % who(name)[0], main=False, nodes=[name])
    if e == "link_rejected":
        return put("有連線被拒絕：%s" % ev.get("reason", ""), "error")
    if e in ("cap_rejected",):
        return put("%s 宣告的能力 %s 不合規格：%s" % (who(name)[0], ev.get("cap"), ev.get("reason")), "error", nodes=[name])
    if e in ("manifest_rejected", "rpc_rejected", "protocol_error"):
        return put("%s 的訊息被 Hub 拒絕：%s" % (who(name)[0], ev.get("reason") or ev.get("detail", "")), "error", nodes=[name])
    if e == "directory":
        return put("能力池更新了（第 %s 版）" % ev.get("rev"), main=False)
    if e in ("app_up", "app_down"):
        return put("%s %s" % (who(name)[0], "接上 Hub" if e == "app_up" else "離開 Hub"), main=False, app=who(name)[1])

    app = ev.get("app")
    if e == "bind":
        bound = ev.get("bound") or []
        extra = "（有多個符合，取第一個）" if ev.get("multiple_candidates") else ""
        if bound:
            nodes = sorted({b.split("/")[0] for b in bound})
            return put("%s 的「%s」綁到 %s%s" % (app, ev.get("need"), "、".join(bound), extra), nodes=nodes)
        return put("%s 的「%s」沒有符合的能力%s" % (app, ev.get("need"), "（選用的，沒關係）" if ev.get("optional") else ""),
                   "info" if ev.get("optional") else "warn")
    if e == "bind_failed":
        return put("%s 啟動不了：需要「%s」（%s），但能力池裡沒有" % (app, ev.get("need"), labels.kind_zh(ev.get("kind"))), "error")
    if e == "app_start":
        return put("%s 啟動了" % app, "ok")
    if e == "app_exit":
        code = ev.get("code")
        if code in (0, None):
            return put("%s 結束了" % app, "info")
        tail = ev.get("stderr") or []
        return put("%s 異常結束（結束碼 %s）%s" % (app, code, "：" + tail[-1] if tail else ""), "error")
    if e == "app_log":
        return put("%s：%s" % (app, plain_msg(ev.get("msg"))), "info")
    if e == "app_error":
        where = {"load": "載入時", "start": "啟動時", "hub": "和 Hub 溝通時", "stop": "停止時"}.get(ev.get("where"), "")
        return put("%s %s出錯：%s" % (app, where, plain_msg(ev.get("msg"))), "error")
    if e == "app_cap_lost":
        return put("%s 用的能力 %s 消失了（裝置離線？）" % (app, ev.get("cap")), "warn",
                   nodes=[str(ev.get("cap", "")).split("/")[0]])
    if e == "app_control":
        act = {"start": "啟動", "stop": "停止", "restart": "重新啟動"}.get(ev.get("action"), ev.get("action"))
        manual = str(ev.get("reason", "")).startswith("手動")
        return put("%s%s %s（%s）" % ("你" if manual else "", act, app, ev.get("reason", "")), "info", main=manual)
    if e == "app_reload":
        files = "、".join(ev.get("files") or [])
        return put("偵測到 %s 的檔案有變動（%s），自動重新啟動" % (app, files), "info")
    if e == "watch":
        return put("「存檔就重跑」已%s" % ("開啟" if ev.get("on") else "關閉"), "info")

    if e == "publish":
        return _publish(ev, ctx, put)
    if e == "rpc_request":
        return _rpc_request(ev, put)
    if e == "rpc_reply":
        return _rpc_reply(ev, item, put)
    if e == "perm":
        return put("%s 要用「%s」：%s" % (who(ev.get("subject"))[0], ev.get("category"),
                                          "允許" if ev.get("decision") == "allow" else "不允許（模式 %s）" % ev.get("mode")),
                   "info" if ev.get("decision") == "allow" else "error", main=ev.get("decision") != "allow")
    if e in ("subscribe", "unsubscribe", "deliver"):
        label = {"subscribe": "訂閱", "unsubscribe": "取消訂閱", "deliver": "收到數據"}[e]
        bad = ev.get("status") not in (None, "ACCEPTED")
        return put("%s %s %s%s" % (who(name)[0], label, ev.get("source", ""), "（被拒絕：%s）" % ev.get("why", "") if bad else ""),
                   "error" if bad else "info", main=bad, nodes=[name])
    return put("%s" % e, main=False)


def _publish(ev, ctx, put):
    name = ev.get("name")
    node = who(name)[0]
    if ev.get("status") not in (None, "ACCEPTED"):
        return put("%s 的數據被拒絕：%s" % (node, ev.get("why", "")), "error", nodes=[name])
    kind = ctx.cap_kind(name, ev.get("cap"))
    val = ev.get("value")
    if kind == "input.button":
        label = ctx.cap_label(name, ev.get("cap")) or ev.get("cap")
        if val == "click":
            return put("%s 按下 %s" % (node, label), "info", nodes=[name])
        if val == "long":
            return put("%s 長按 %s" % (node, label), "info", nodes=[name])
        return put("%s 的 %s %s" % (node, label, "按下去" if val == "down" else "放開"), "info", main=False, nodes=[name])
    if kind == "input.touch" and isinstance(val, dict):
        k = {"tap": "點了", "down": "手指按下", "move": "手指滑動", "up": "手指離開"}.get(val.get("kind"), val.get("kind"))
        return put("%s 的螢幕被%s（%s, %s）" % (node, k, val.get("x"), val.get("y")), "info",
                   main=val.get("kind") == "tap", nodes=[name])
    if kind in labels.SENSOR_ZH:
        data = ev.get("data", "value")
        unit = {("sense.temperature", "value"): "°C", ("sense.humidity", "value"): "%",
                ("sense.battery", "value"): "%", ("sense.battery", "voltage"): "mV"}.get((kind, data), "")
        sub = {"voltage": "電壓"}.get(data, "")
        return put("%s 回報%s%s %s%s" % (node, labels.SENSOR_ZH[kind], sub, _num(val), unit), "info", nodes=[name])
    return put("%s 發布了數據 %s" % (node, ev.get("data", "")), "info", main=False, nodes=[name])


def _num(v):
    return ("%.1f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def _rpc_request(ev, put):
    caller, app = who(ev.get("caller"))
    target = ev.get("target")
    method = ev.get("method")
    if ev.get("status") == "failed":
        return put("%s 呼叫 %s 的 %s 失敗：%s" % (caller, who(target)[0], method, _err_text(ev.get("error"))), "error",
                   app=app, nodes=[target])
    if method == "show":
        n = len((ev.get("args") or {}).get("scene", {}).get("elements", []))
        return put("%s 請 %s 顯示新畫面（%d 個元素）" % (caller, who(target)[0], n), main=False, app=app, nodes=[target])
    if method == "inject":
        return put("%s 在 %s 注入 %s" % (caller, who(target)[0], (ev.get("args") or {}).get("cap")), main=False, app=app,
                   nodes=[target])
    return put("%s 呼叫 %s 的 %s" % (caller, who(target)[0], method), main=False, app=app, nodes=[target])


def _rpc_reply(ev, item, put):
    caller, app = who(ev.get("caller"))
    target = ev.get("target")
    method = ev.get("method")
    tname = who(target)[0]
    if not ev.get("ok"):
        return put("%s 呼叫 %s 的 %s 失敗：%s" % (caller, tname, method, _err_text(ev.get("error"))), "error",
                   app=app, nodes=[target])
    res = ev.get("result") or {}
    if method == "show":
        if res.get("ok"):
            return put("%s 請 %s 顯示新畫面 → 成功" % (caller, tname), "ok", app=app, nodes=[target])
        item["rejected"] = ev.get("hub_rpc")
        return put("%s 拒絕了 %s 的畫面：%s" % (tname, caller, reject_sentence(res.get("error"))), "error", app=app, nodes=[target])
    if method == "inject" and not res.get("ok", True):
        return put("%s 的注入失敗：%s" % (tname, res.get("error")), "error", app=app, nodes=[target])
    return put("%s 的 %s 回覆了 %s" % (tname, method, "成功"), "info", main=False, app=app, nodes=[target])
