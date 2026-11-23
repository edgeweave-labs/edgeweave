"""weave deploy：小專案上線到正式場（SPEC-DEPLOY）。以及 weave hub --production：正式場 Hub 本身。

  weave deploy <app> --to <節點> [--to <節點>…] [--version <commit>] [--replace] [--confirm 權限] [--set 鍵=值]
                                  上線（沒有 --to 而且已經上線過＝維持原本的裝置；--version 沒給＝最近動過 apps/<app>/ 的 commit）
  weave deploy check <app> [--to …] [--version …]   只做上線前檢查，不上線
  weave deploy status [<app>] [--readback]           線上狀態（--readback：從在線的螢幕即時讀回畫面當證據）
  weave deploy rollback <app> [--version <commit>]   回到上一版（或最近上線過的某一版）
  weave deploy stop <app>                            停止（裝置保留最後一張畫面）
  weave deploy retry <app>                           故障或停止之後，重新啟動目前的版本
  weave deploy nodes                                 正式場知道的裝置：種類、在不在線、誰在用
  weave deploy versions <app>                        可上線的版本與最近上線過的版本
  weave deploy set <app> 鍵=值… [--reset 鍵]         覆寫設定值（不產生新版本）
  weave deploy node-kind <節點> <fw-host|device|unknown>   登記節點種類（模擬節點自動認出）
  weave deploy schedule <節點>/<能力> [--slot HH:MM-HH:MM=頁面,頁面]… [--prev-key 鍵 --next-key 鍵] [--page-sound on|off] [--replace] [--confirm 權限]
                                  螢幕排程：依時段換 app，兩頁以上的時段用兩顆鍵換頁（沒給 --slot＝看現況；--clear [--keep app]＝回到單一 app）
                                  凍結時段：頁面寫 freeze（--slot 01:00-07:00=freeze）＝這段時間沒有任何 app 能畫，螢幕停在最後一張，會睡的節點睡到時段結束

連線資訊在正式場的狀態目錄（<state>/hub.json，--state-dir 或環境變數 EDGEWEAVE_STATE_DIR；預設 ~/.local/state/edgeweave）。
輸出預設是白話摘要，--json 給 agent；完整輸出在 out/logs/。
"""
import asyncio
import json
import os
import secrets
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUBCOMMANDS = {"check", "status", "rollback", "stop", "retry", "nodes", "versions", "set", "node-kind", "schedule", "up"}
STATE_LABEL = {"running": "線上運作", "applying": "啟動中（等第一張畫面）", "waiting_wake": "等它醒來換上", "faulted": "故障（已停掉）",
               "stopped": "已停止", "offline": "離線", "sleeping": "睡眠中"}
LINK_LABEL = {"online": "在線", "sleeping": "睡眠中", "overdue": "超過預期時間還沒醒", "lost": "失聯", "offline": "離線"}


def add_parser(sub):
    p = sub.add_parser("deploy", help="小專案上線到正式場：上線、check、status、rollback、stop、retry、nodes、versions、set、node-kind、schedule")
    p.add_argument("words", nargs="*", help="<app>，或 check／status／rollback／stop／retry／nodes／versions／set／node-kind／schedule 加參數")
    p.add_argument("--to", action="append", default=None, metavar="節點", help="要上線的裝置（可重複；完整清單）")
    p.add_argument("--version", default=None, metavar="commit", help="版本（git commit；預設是最近動過 apps/<app>/ 的那個）")
    p.add_argument("--replace", action="store_true", help="允許取代正在用同一個能力的別的小專案")
    p.add_argument("--confirm", action="append", default=None, metavar="權限", help="同意新增的權限類別（read／control／capture／network，可重複或逗號分隔）")
    p.add_argument("--set", action="append", default=None, metavar="鍵=值", help="順便覆寫設定值（可重複）")
    p.add_argument("--reset", action="append", default=None, metavar="鍵", help="set：恢復某個設定的預設值")
    p.add_argument("--recheck", action="store_true", help="強制重跑模擬檢查（預設同一版同規格用上次的結果）")
    p.add_argument("--no-sim", action="store_true", help="check：不跑模擬檢查")
    p.add_argument("--wait", type=float, default=None, metavar="秒", help="最多等幾秒讓在線的裝置畫出第一張畫面並讀回（預設 15；0＝不等）")
    p.add_argument("--readback", action="store_true", help="status：即時讀回在線螢幕的畫面")
    p.add_argument("--slot", action="append", default=None, metavar="HH:MM-HH:MM=頁面,頁面", help="schedule：一個時段和它的頁面（可重複；本地時間、終點不含、可跨午夜、合起來要蓋滿 24 小時）；頁面寫 freeze＝凍結時段（不刷新）")
    p.add_argument("--prev-key", default=None, metavar="鍵", help="schedule：上一頁的鍵（input.button 的能力 id；預設是板子宣告的 LEFT）")
    p.add_argument("--next-key", default=None, metavar="鍵", help="schedule：下一頁的鍵（預設是板子宣告的 RIGHT）")
    p.add_argument("--page-sound", choices=("on", "off"), default=None, help="schedule：按鍵換頁時先響一聲（上一頁低、下一頁高）；沒給＝節點有 audio.tone 就響")
    p.add_argument("--clear", action="store_true", help="schedule：清除排程，回到單一 app")
    p.add_argument("--keep", default=None, metavar="app", help="schedule --clear：留下哪個 app（預設是現在螢幕上那一頁）")
    p.add_argument("--limit", type=int, default=None, help="versions：列幾個")
    p.add_argument("--state-dir", default=None, metavar="目錄", help="正式場的狀態目錄")


# ================================================================ 正式場 Hub（weave hub --production）

def state_dir_of(a):
    from hub.deploystate import default_state_dir
    return Path(a.state_dir).expanduser() if getattr(a, "state_dir", None) else default_state_dir()


def serve(a, die):
    from hub.deploystate import StateError, StateLocked
    try:
        return asyncio.run(_serve(a))
    except StateLocked as e:
        return die(str(e), a.json, 1)
    except StateError as e:
        return die(str(e), a.json, 1)
    except (ValueError, ConnectionError, OSError) as e:
        return die(str(e), a.json, 1)


async def _serve(a):
    from cli import hubfile
    from hub import auth as hub_auth
    from hub.control import HubControl
    from hub.deploy import Deployer
    from hub.deploystate import StateDir
    from hub.hub import Hub
    from hub.trace import Trace
    state = StateDir(state_dir_of(a))
    state.lock()
    trace = None
    hub = deployer = None
    try:
        lan_kw = {}
        if getattr(a, "listen_lan", None):
            host, _, lport = a.listen_lan.rpartition(":")
            hub_auth.check_listen(host, {"x": b""})
            lan_kw = {"keys": hub_auth.keys_from_env(hub_auth.load_env(a.secrets)), "lan_listen": (host, int(lport or 0))}
        token = secrets.token_hex(16)
        tpath = state.new_trace_path()
        trace = Trace(tpath, max_events=5000)
        from hub.nightwash import NightWash
        hub = Hub(token, trace=trace, port=a.port, night_wash=NightWash.from_env(state_path=state.path / "nightwash.json"), **lan_kw)   # 每天夜間洗白一次（hub/nightwash.py）
        await hub.start()
        control = HubControl(hub, state.path / "no-dev-apps")      # 正式場不跑開發目錄裡的 app：只有上線的版本
        from plugins import sources as plugin_sources
        if getattr(a, "workspace", None):
            srcs = [plugin_sources.AppSource(plugin_sources.WORKSPACE, Path(a.workspace).expanduser()), plugin_sources.examples_source()]
        else:
            srcs = plugin_sources.app_sources()
        deployer = Deployer(hub, state, sources=srcs)    # 工作區（每個 app 自己的 repo）、範例（平台 repo）
        control.extensions["deploy"] = deployer
        from hub.firmware import FirmwareManager
        FirmwareManager(hub, state.path / "firmware")   # 韌體 OTA 公告在 <state>/firmware/latest.json
        from hub.nodehealth import NodeHealth
        NodeHealth(hub, state.path)                      # 節點異常重開機的證據在 <state>/nodes/<名稱>/resets.jsonl（weave device health 讀）
        await deployer.start()
        from hub.devices import Devices
        devices = Devices(deployer)                      # my devices: rename, remove (undoable), restore (hub/devices.py)
        control.extensions["devices"] = devices
        devices.expire()
        info = {"host": "127.0.0.1", "port": hub.port, "token": token, "pid": os.getpid(), "mode": "production",
                "state_dir": str(state.path)}
        if hub.lan_port:
            info.update(lan_host=hub.lan[0], lan_port=hub.lan_port)   # ble-bridge 要接這個（實體節點走 HMAC，不收 token）
        hubfile.write(info, state.hub_file)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        print("正式場 Hub 在 127.0.0.1:%d 執行（狀態目錄 %s，trace %s）。Ctrl-C 結束。" % (hub.port, state.path, tpath), flush=True)
        if hub.lan_port:
            print("區網監聽：%s:%d（只收有金鑰的節點，HMAC 認證；不加密，見 docs/auth.md）" % (hub.lan[0], hub.lan_port), flush=True)
        n = len(deployer.data["deployments"])
        print("狀態裡有 %d 個上線的小專案，會在對應的裝置連上之後自動接回。管理：bin/weave deploy status" % n, flush=True)
        await stop.wait()
    finally:
        if deployer is not None:
            await deployer.shutdown()
        if hub is not None:
            await hub.stop()
        if trace is not None:
            trace.close()
        try:
            hubfile.remove(state.hub_file)
        except OSError:
            pass
        state.unlock()
    return 0


# ================================================================ 指令

async def rpc(a, method, args, timeout=180.0):
    from cli import hubfile
    from hub.client import RpcError
    path = a.hub_file if a.hub_file != str(hubfile.DEFAULT) else str(state_dir_of(a) / "hub.json")
    info = hubfile.read(path)
    c = await hubfile.tool_client(info)
    try:
        try:
            return await c.rpc(c.hub_id, "deploy", method, args, timeout=timeout)
        except RpcError as e:
            if "no_such_capability" in str(e) or "no_such_method" in str(e):
                raise RuntimeError("連到的 Hub 不是正式場（沒有上線介面）。正式場用 `bin/weave hub --production` 啟動。") from None
            raise
    finally:
        await c.close()


def _hhmm(t):
    return time.strftime("%H:%M", time.localtime(t)) if t else "—"


def _ago(now, t):
    if not t:
        return "—"
    s = max(0, int(now - t))
    return "剛剛" if s < 5 else "%d 秒前" % s if s < 90 else "%d 分鐘前" % (s // 60) if s < 5400 else "%d 小時前" % (s // 3600)


def _in(sec):
    if sec is None:
        return "時間還不知道"
    return "約 %d 秒後" % sec if sec < 90 else "約 %d 分鐘後" % ((sec + 30) // 60) if sec < 5400 else "約 %.1f 小時後" % (sec / 3600)


def lines_deployment(d, now):
    out = ["● %s　版本 %s（%s）　%s" % (d["app"], d["short"], d["subject"] or "無說明", STATE_LABEL.get(d["state"], d["state"])),
           "  " + d["headline"]]
    for t in d["targets"]:
        what = "%s（%s）" % (t["node"], t["kind_label"])
        st = STATE_LABEL.get(t["state"], t["state"])
        extra = ""
        if t["state"] == "waiting_wake" or (t["asleep"] and t["state"] == "running"):
            extra = "　睡眠中，下次醒來 %s" % ("%s（%s）" % (_hhmm(t["next_wake_at"]), _in(t["wake_in_seconds"])) if t["next_wake_at"] else "時間還不知道")
            if t["link"] in ("overdue", "lost"):
                extra += "　【%s】" % LINK_LABEL[t["link"]]
        out.append("  - %s：%s　最後更新 %s%s" % (what, st, _ago(now, t["last_update"]), extra))
        ev = t.get("evidence")
        if ev and ev.get("sha256"):
            out.append("      讀回的畫面（%s）：node_id %s、boot_id %s、像素 sha256 %s…%s　%s" % (
                _ago(now, ev.get("at")), ev["node_id"], ev["boot_id"], ev["sha256"][:16],
                "" if ev.get("sha256_verified") else "（雜湊不符！）",
                "" if ev.get("real_device") else "【不是真機結果】"))
            out.append("      圖：%s" % ev["png"])
        elif ev:
            out.append("      畫面讀不到：%s" % ev.get("reason"))
    if d.get("fault"):
        out.append("  故障：%s（%s）" % (d["fault"]["reason"], _hhmm(d["fault"]["at"])))
        for e in d["fault"].get("errors", [])[-3:]:
            out.append("    · " + e)
    labels = d["permissions"]["labels"]
    out.append("  權限：%s" % ("、".join(labels[p] for p in d["permissions"]["uses"]) or "無"))
    ov = d["settings"]["overrides"]
    if ov:
        out.append("  設定覆寫：" + "、".join("%s＝%s" % kv for kv in sorted(ov.items())))
    if d.get("previous"):
        out.append("  上一版：%s（weave deploy rollback %s）" % (d["previous"], d["app"]))
    return out


def lines_schedule(v):
    """一個螢幕排程的白話現況。"""
    now = v["now"]
    out = ["● %s　現在 %s　時段 %s-%s" % (v["key"], now["time"], v["slots"][now["slot"]]["start"], v["slots"][now["slot"]]["end"])]
    for sl in v["slots"]:
        out.append("  %s-%s　%s%s" % (sl["start"], sl["end"], "凍結（不刷新）" if sl.get("freeze") else " → ".join(sl["pages"]),
                                     "　← 現在" if sl["current"] else ""))
    page = now["page"]
    frozen = bool(v["slots"][now["slot"]].get("freeze"))
    if frozen:
        out.append("  這個時段凍結：沒有任何 app 能畫，螢幕停在最後一張；會睡的節點睡到時段結束")
    else:
        out.append("  這個時段現在顯示：%s%s" % (page or "（頁面都沒在線上）",
                                          "（第 %d 頁／共 %d 頁）" % (now["index"] + 1, now["pages"]) if now["pages"] > 1 else ""))
    if v["on_screen"] and v["on_screen"] != page and not frozen:
        out.append("  螢幕上現在畫的是 %s 的畫面（等它醒來或下一次更新換成 %s）" % (v["on_screen"], page or "—"))
    if now["keys_lent"]:
        out.append("  換頁提示音：%s" % ("響（上一頁低、下一頁高）" if v["page_sound"]["active"] else "不響"))
        out.append("  換頁鍵：%s 上一頁、%s 下一頁（平台借走，不會送給頁面 app）" % (v["keys"]["prev"], v["keys"]["next"]))
    elif not frozen:
        out.append("  這個時段只有一頁：不借鍵")
    if v["to_boundary_seconds"] is not None:
        out.append("  離下一個時段交界 %s；會睡的節點下次醒來時間不會超過交界" % _in(v["to_boundary_seconds"]))
    off = [p["app"] for p in v["pages"] if not p["live"]]
    if off:
        out.append("  沒在線上的頁面：%s（換頁會跳過）" % "、".join(off))
    return out


def lines_check(c):
    out = [c["message"]]
    if c.get("version"):
        out.append("  版本：%s（%s）" % (c["short"], c["subject"] or "無說明"))
    for n in c["nodes"]:
        mark = "可以" if n["fits"] else "不行"
        why = "" if n["fits"] else "：" + "；".join(n["reasons"])
        use = "　現在由 %s 使用" % "、".join(n["used_by"]) if n["used_by"] else ""
        state = "在線" if n["online"] else ("睡眠中" if n["sleepy"] else "離線")
        out.append("  - %s（%s，%s）%s%s%s" % (n["name"], n["kind_label"], state, mark, why, use))
    for r in c["reasons"]:
        out.append("  擋住的原因：" + r)
    for x in c["conflicts"]:
        out.append("  佔用：" + x["text"])
    p = c["permissions"]
    if p:
        out.append("  會用到的權限：%s%s" % ("、".join(p["labels"][x] for x in p["uses"]) or "無",
                                       "　新增：" + "、".join(p["labels"][x] for x in p["new"]) if p["new"] else ""))
    sc = c["sim_check"]
    if sc.get("state") in ("ran", "cached"):
        out.append("  模擬檢查（%s）：%s；畫出 %d 張，板子 %s，%.1f 秒%s" % (
            "上次的結果" if sc["state"] == "cached" else "剛跑的", "通過" if sc["ok"] else "沒通過", sc.get("pictures", 0),
            "、".join(sc.get("boards", [])), sc.get("seconds", 0), "" if sc["ok"] else "　→ " + "；".join(sc.get("reasons", []) + sc.get("errors", []) + sc.get("rejected", []))))
        out.append("    （這是模擬節點的結果，不是真機的結果）")
    elif sc.get("state") == "skipped":
        out.append("  模擬檢查：略過（%s）" % sc.get("why"))
    for w in c["warnings"]:
        out.append("  注意：" + w)
    return out


def lines_nodes(nodes, now):
    out = []
    for n in nodes:
        st = "在線" if n["online"] else LINK_LABEL.get(n["link"], n["link"])
        wake = "" if not n["sleepy"] else "　會深睡%s" % ("，預計 %s 醒來" % _hhmm(n["next_wake_at"]) if n["next_wake_at"] and not n["online"] else "")
        out.append("- %s　%s　%s　板子 %s%s" % (n["name"], n["kind_label"], st, n["board"] or "—", wake))
        for c in n["caps"]:
            out.append("    %s（%s）%s" % (c["label"], c["id"], "　現在由 %s 使用" % c["used_by"] if c["used_by"] else ""))
    return out or ["正式場還沒有任何裝置連上來過。"]


def run(a, die, Report):
    words = list(a.words)
    sub = words[0] if words and words[0] in SUBCOMMANDS else None
    if sub is None and words:
        sub, words = "up", ["up"] + words
    if sub is None:
        return die("要做什麼？例如：weave deploy <app> --to <節點>、weave deploy status、weave deploy nodes", a.json, 2)
    rest = words[1:]
    rep = Report("deploy-" + sub, a.json)
    try:
        res = asyncio.run(_dispatch(a, sub, rest, rep))
    except RuntimeError as e:
        return die(str(e), a.json, 1)
    except Exception as e:  # noqa: BLE001
        from cli import hubfile
        if isinstance(e, hubfile.NoHub):
            return die("沒有在跑的正式場 Hub：%s。先啟動：bin/weave hub --production" % e, a.json, 1)
        if isinstance(e, ValueError):
            return die(str(e), a.json, 2)
        return die("%s: %s" % (type(e).__name__, e), a.json, 1)
    return res


def _need(rest, what):
    if not rest:
        raise ValueError("缺少%s。" % what)
    return rest[0]


def _kv(items):
    out = {}
    for it in items or []:
        if "=" not in it:
            raise ValueError("設定要寫成 鍵=值，不是 %r" % it)
        k, v = it.split("=", 1)
        try:
            out[k] = json.loads(v)
        except ValueError:
            out[k] = v
    return out


def _confirm(a):
    out = []
    for x in a.confirm or []:
        out += [y for y in x.split(",") if y]
    return out


async def _schedule(a, rest, rep):
    from hub import schedule as S
    target = _need(rest, "螢幕（<節點>/<能力>，例如 e1002-1/screen）")
    node, _, cap = target.partition("/")
    cap = cap or "screen"
    if a.clear:
        r = await rpc(a, "schedule_clear", {"node": node, "cap": cap, **({"keep": a.keep} if a.keep else {})})
        return _show_reply(rep, r, time.time())
    if not a.slot:
        r = await rpc(a, "schedule_get", {"node": node, "cap": cap})
        if not r["schedules"]:
            rep.say("%s/%s 沒有排程（單一 app）。設定：weave deploy schedule %s/%s --slot 07:00-22:00=app1,app2 --slot 22:00-07:00=app3" % (node, cap, node, cap))
        for v in r["schedules"]:
            for l in lines_schedule(v):
                rep.say(l)
        rep.data.update(r)
        return rep.finish()
    args = {"node": node, "cap": cap, "slots": [S.parse_slot_spec(x) for x in a.slot]}
    if a.prev_key:
        args["prev_key"] = a.prev_key
    if a.next_key:
        args["next_key"] = a.next_key
    if a.page_sound:
        args["page_sound"] = a.page_sound == "on"
    if a.replace:
        args["replace"] = True
    if a.confirm:
        args["confirm"] = _confirm(a)
    r = await rpc(a, "schedule_set", args)
    rep.say(r["message"])
    if not r["ok"]:
        for x in r.get("reasons", []):
            if x != r["message"] and not r["message"].endswith(x):
                rep.say("  " + x)
        if r.get("code") == "conflict":
            rep.say("  要換掉的話加 --replace。")
        if r.get("code") == "needs_confirm":
            rep.say("  同意的話加 --confirm %s。" % ",".join(r["needs_confirm"]))
    if r.get("schedule"):
        for l in lines_schedule(r["schedule"]):
            rep.say(l)
    rep.ok = r["ok"]
    rep.data.update(r)
    return rep.finish()


async def _dispatch(a, sub, rest, rep):
    now = time.time()
    if sub == "schedule":
        return await _schedule(a, rest, rep)
    if sub in ("up", "check"):
        app = _need(rest, "小專案名稱")
        args = {"app": app}
        if a.version:
            args["version"] = a.version
        if a.to:
            args["nodes"] = [x for t in a.to for x in t.split(",") if x]
        if a.recheck:
            args["recheck"] = True
        if sub == "check":
            if a.no_sim:
                args["sim"] = False
            r = await rpc(a, "check", args)
            for l in lines_check(r):
                rep.say(l)
            rep.ok = r["ok"]
            rep.data.update(r)
            return rep.finish()
        if a.replace:
            args["replace"] = True
        if a.confirm:
            args["confirm"] = _confirm(a)
        if a.set:
            args["settings"] = _kv(a.set)
        if a.wait is not None:
            args["wait"] = a.wait
        return _show_reply(rep, await rpc(a, "deploy", args), now)
    if sub == "rollback":
        args = {"app": _need(rest, "小專案名稱")}
        if a.version:
            args["to"] = a.version
        if a.replace:
            args["replace"] = True
        if a.wait is not None:
            args["wait"] = a.wait
        return _show_reply(rep, await rpc(a, "rollback", args), now)
    if sub in ("stop", "retry"):
        args = {"app": _need(rest, "小專案名稱")}
        if sub == "retry" and a.wait is not None:
            args["wait"] = a.wait
        return _show_reply(rep, await rpc(a, sub, args), now)
    if sub == "set":
        app = _need(rest, "小專案名稱")
        args = {"app": app, "values": _kv(rest[1:]) if rest[1:] else {}, "reset": a.reset or []}
        if not args["values"] and not args["reset"]:
            raise ValueError("要覆寫什麼？例如：weave deploy set ai-quota interval_minutes=30")
        return _show_reply(rep, await rpc(a, "set_settings", args), now)
    if sub == "node-kind":
        if len(rest) < 2:
            raise ValueError("用法：weave deploy node-kind <節點> <fw-host|device|unknown>")
        return _show_reply(rep, await rpc(a, "register_node", {"node": rest[0], "kind": rest[1]}), now)
    if sub == "status":
        args = {}
        if rest:
            args["app"] = rest[0]
        if a.readback:
            args["readback"] = True
        r = await rpc(a, "status", args)
        if not r["deployments"] and not r.get("available"):
            rep.say("正式場上沒有任何上線的小專案，工作區裡也沒有小專案。上線：bin/weave deploy <app> --to <節點>")
        for d in r["deployments"]:
            for l in lines_deployment(d, r["now"]):
                rep.say(l)
        for v in r.get("available") or []:
            if v.get("version"):
                rep.say("● %s　未安裝（最新可上線版本 %s）　%s" % (v["id"], v["version"], v.get("summary") or ""))
            else:
                rep.say("○ %s　未安裝（還沒 commit，不能上線）　%s" % (v["id"], v.get("summary") or ""))
        rep.data.update(r)
        return rep.finish()
    if sub == "nodes":
        r = await rpc(a, "nodes", {})
        for l in lines_nodes(r["nodes"], now):
            rep.say(l)
        rep.data.update(r)
        return rep.finish()
    if sub == "versions":
        args = {"app": _need(rest, "小專案名稱")}
        if a.limit:
            args["limit"] = a.limit
        r = await rpc(a, "versions", args)
        rep.say(r["message"] + ("；工作目錄有還沒 commit 的改動（不會上線）" if r.get("dirty") else ""))
        for v in r["versions"]:
            tag = "　← 線上" if v.get("online") else "　（上線過）" if v.get("deployed_before") else ""
            rep.say("  %s　%s　%s%s" % (v["short"], time.strftime("%m-%d %H:%M", time.localtime(v["at"])), v["subject"], tag))
        rep.ok = r["ok"]
        rep.data.update(r)
        return rep.finish()
    raise ValueError("不認得的子指令：%s" % sub)


def _show_reply(rep, r, now):
    rep.say(r["message"])
    if not r["ok"]:
        for x in r.get("reasons", []):
            if x != r["message"] and not r["message"].endswith(x):
                rep.say("  " + x)
        if r.get("code") == "conflict":
            rep.say("  要換掉的話加 --replace。")
        if r.get("code") == "needs_confirm":
            rep.say("  同意的話加 --confirm %s。" % ",".join(r["needs_confirm"]))
        if r.get("check"):
            for l in lines_check(r["check"])[1:]:
                rep.say(l)
    if r.get("deployment"):
        for l in lines_deployment(r["deployment"], time.time()):
            rep.say(l)
    rep.ok = r["ok"]
    rep.data.update(r)
    return rep.finish()
