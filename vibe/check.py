"""一次「重跑小專案、等它畫完、從每個螢幕讀回畫面、判斷成不成功」。

agent 用它（`bin/weave vibe check`）自己驗證，工作台在每一輪結束時用同一份程式獨立再驗一次——不採信 agent 的說法。
只用 Hub 的對外介面：hub.control（info／trace_since）、hub.deploy（drafts／draft_start：草稿在模擬裝置上跑）和節點的 display.scene.snapshot。
判斷成功的條件（全部要成立）：app 在跑、沒有 app_error／綁定失敗、重跑之後沒有任何一個 show 被螢幕拒絕、
app 綁到的每個螢幕都至少成功畫過一次。畫面讀回時節點身分（node_id／boot_id／sha256）對不上也算失敗。
"""
import asyncio
import time
from pathlib import Path

import i18n
from cli import hubfile, imaging
from hub.client import RpcError
from workbench import narrate, outline

LANG = "zh-TW"        # 這份回饋是給 vibe 的 agent 讀的，用中文寫（語言檔的繁中）


class CheckError(Exception):
    pass


def _problem(kind, text, node=None, sev="error", **extra):
    p = {"sev": sev, "kind": kind, "text": text, "node": node}
    p.update(extra)
    return p


async def run_check(info, app, out_dir, restart=True, quiet=0.8, timeout=10.0, name=None, app_dir=None):
    """info：hub.json 的內容；app_dir：小專案資料夾（給的話先檢查 app.toml 的 id）。回傳 dict（見檔案開頭）。連不上 Hub 時丟 CheckError。"""
    t_start = time.monotonic()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        c = await hubfile.tool_client(info, name or "check-%d" % int(time.time() * 1000 % 100000))
    except (OSError, ConnectionError, asyncio.TimeoutError) as e:
        raise CheckError("連不上 Hub：%s" % e) from None
    try:
        res = await _check(c, app, out_dir, restart, quiet, timeout, t_start)
        bad = _id_problem(app, app_dir)
        if bad:
            res["problems"] = [bad] + [x for x in res["problems"] if x["kind"] != "no_picture"]   # 看不到畫面是 id 不對的結果
            res["ok"] = False
        return res
    finally:
        await c.close()


def _id_problem(app, app_dir):
    if app_dir is None:
        return None
    import tomllib
    try:
        got = tomllib.loads((Path(app_dir) / "app.toml").read_text(encoding="utf-8")).get("id")
    except (OSError, ValueError):
        return None
    if got != app:
        return _problem("bad_id", "app.toml 的 id 是「%s」，但這個小專案的資料夾叫「%s」：id 要和資料夾名稱一樣（不要改它）" % (got, app))
    return None


async def _check(c, app, out_dir, restart, quiet, timeout, t_start):
    async def hub(method, **args):
        return await c.rpc(c.hub_id, "hub", method, args, timeout=20.0)

    async def deploy(method, **args):
        return await c.rpc(c.hub_id, "deploy", method, args, timeout=40.0)

    problems, logs = [], []
    first = (await deploy("drafts", app=app))["drafts"]
    if not first:
        raise CheckError("這個小專案沒有草稿（還沒有模擬裝置在跑它）")
    mine = set(first[0]["targets"])                      # the simulated devices of the draft: the screens that are judged
    nodes = {n["name"]: n for n in c.directory["nodes"] if n["name"] in mine}
    screens = {}
    for n in nodes.values():
        for cap in n["caps"]:
            if cap["kind"] == "display.scene":
                screens[(n["name"], cap["id"])] = {"node": n["name"], "cap": cap["id"], "spec": cap["spec"],
                                                   "node_id": n["node_id"], "boot_id": n["boot_id"]}
    inf = await hub("info")
    after = inf["last"]
    if restart:
        r = await deploy("draft_start", app=app)
        if not r.get("ok"):                                   # the app cannot start at all (app.toml, a need nothing provides): that is the finding, not a failure of the check
            why = "；".join(r.get("reasons") or [r.get("message") or "原因不明"])
            return {"ok": False, "app": app, "state": "failed", "screens": [], "logs": [], "seconds": round(time.monotonic() - t_start, 1),
                    "problems": [_problem("not_running", "小專案沒有跑起來：" + why)]}
    pending = {}                       # hub_rpc -> scene（forwarded 的 show）
    shown, rejected, errors = {}, [], []
    state, item = "stopped", None
    deadline = time.monotonic() + timeout
    last_hit = time.monotonic()
    seen_run = None
    while True:
        wait = max(0.0, min(0.4, deadline - time.monotonic()))
        r = await hub("trace_since", after=after, limit=500, wait=wait)
        for ev in r["events"]:
            after = ev["n"]
            kind = ev["ev"]
            if kind == "rpc_request" and ev.get("method") == "show" and ev.get("status") == "forwarded":
                pending[ev["hub_rpc"]] = (ev.get("args") or {}).get("scene") or {}
            elif kind == "rpc_reply" and ev.get("method") == "show" and ev.get("caller") == "draft:" + app:
                scene = pending.pop(ev.get("hub_rpc"), None)
                res = ev.get("result") or {}
                key = (ev.get("target"), ev.get("cap"))
                last_hit = time.monotonic()
                if ev.get("ok") and res.get("ok"):
                    shown[key] = {"scene": scene}
                else:
                    rejected.append({"node": ev.get("target"), "cap": ev.get("cap"), "error": res.get("error") or ev.get("error"),
                                     "scene": scene})
            elif ev.get("app") == app and kind in ("app_error", "bind_failed"):
                errors.append(ev)
                last_hit = time.monotonic()
            elif ev.get("app") == app and kind == "app_exit" and ev.get("code") not in (0, None):
                errors.append(ev)
                last_hit = time.monotonic()
            elif ev.get("app") == app and kind == "app_log":
                logs.append(str(ev.get("msg", ""))[:300])
        drafts = (await deploy("drafts", app=app))["drafts"]
        item = drafts[0] if drafts else None
        if item is None:
            raise CheckError("找不到 %s 的草稿（%s/app.toml 在嗎？）" % (app, app))
        state = item["state"]
        want = {(b.split("/")[0], b.split("/")[1]) for need in item["needs"] if need["kind"] == "display.scene" for b in need["bound"]}
        now = time.monotonic()
        if state == "failed" and now - last_hit >= 0.3:
            break
        if state == "waiting" and now - last_hit >= 1.5:
            break
        if state == "running" and want and want <= set(shown) | {(x["node"], x["cap"]) for x in rejected} \
                and now - last_hit >= quiet:
            break
        if state == "running" and not want and now - last_hit >= quiet + 1.2:
            break
        if now >= deadline:
            break

    # ---- 判斷
    if state == "failed":
        msg = (item.get("problem") or (item.get("last_error") or {}).get("msg") or "原因不明")
        problems.append(_problem("not_running", "小專案沒有跑起來：" + i18n.text(narrate.plain_msg(msg), LANG)))
    elif state == "waiting":
        problems.append(_problem("not_running", "小專案在等能力上線：" + (item.get("problem") or "還缺少必要的能力")))
    elif state != "running":
        problems.append(_problem("not_running", "小專案已經停止了"))
    for ev in errors:
        text = ev.get("msg") or ev.get("reason") or ev["ev"]
        where = ev.get("where") or ev["ev"]
        problems.append(_problem("app_error", "小專案出錯（%s）：%s" % (where, i18n.text(narrate.plain_msg(text), LANG)), raw=text))
    outlines = []
    for i, rj in enumerate(rejected):
        scr = screens.get((rj["node"], rj["cap"]))
        err = rj["error"] or ""
        p = _problem("rejected", "%s 拒絕了畫面：%s（原話：%s）" % (rj["node"], i18n.text(narrate.reject_sentence(err), LANG), err), node=rj["node"], raw=err)
        if scr is not None and rj["scene"]:
            try:
                png, info = outline.describe(scr["spec"], rj["scene"], LANG)
                path = out_dir / ("rejected-%s-%d.png" % (rj["node"], i + 1))
                path.write_bytes(png)
                p["outline"] = str(path)
                p["elements"] = [{"n": e["n"], "kind": e["kind_label"], "ok": e["ok"], "reason": e["reason"], "text": e["text"], "box": e["box"]}
                                 for e in info["elements"] if not e["ok"]][:8]
            except Exception:  # noqa: BLE001  輪廓圖失敗不能讓檢查本身失敗
                pass
        problems.append(p)
        outlines.append(p.get("outline"))
    if state == "running":
        want = {(b.split("/")[0], b.split("/")[1]) for need in item["needs"] if need["kind"] == "display.scene" for b in need["bound"]}
        for node, cap in sorted(want - set(shown)):
            if not any(x["node"] == node and x["cap"] == cap for x in rejected):
                problems.append(_problem("no_picture", "%s 還沒有任何畫面：小專案綁到了這個螢幕，但在 %.0f 秒內沒有畫上去" % (node, timeout), node=node))
        if not want:
            problems.append(_problem("no_screen", "小專案沒有綁到任何螢幕（app.toml 要有 kind = \"display.scene\" 的 needs）", sev="warn"))

    # ---- 從每個螢幕讀回畫面（節點即時讀回，不是 trace）
    results = []
    for (node, cap), scr in sorted(screens.items()):
        rec = {"node": node, "cap": cap, "width": scr["spec"]["width"], "height": scr["spec"]["height"],
               "refresh": scr["spec"]["refresh"], "shown": (node, cap) in shown, "png": None}
        try:
            s = await c.rpc(scr["node_id"], cap, "snapshot", {}, timeout=10.0)
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            rec["error"] = str(e)
            problems.append(_problem("snapshot", "%s 讀不回畫面：%s" % (node, e), node=node))
            results.append(rec)
            continue
        ok_hash = imaging.sha256(s["pixels"]) == s["sha256"]
        ok_id = s["node_id"] == scr["node_id"] and s["boot_id"] == scr["boot_id"]
        path = out_dir / ("%s.png" % node)
        imaging.save_png(path, s["width"], s["height"], s["palette"], s["pixels"])
        used = imaging.colors_used(s["palette"], s["pixels"])
        rec.update(png=str(path), sha256=s["sha256"], node_id="0x%016x" % s["node_id"], boot_id=s["boot_id"],
                   identity_ok=ok_hash and ok_id, colors=used, blank=len(used) <= 1)
        if not (ok_hash and ok_id):
            problems.append(_problem("identity", "%s 讀回的身分或雜湊對不上，這張圖不能當證據" % node, node=node))
        if rec["shown"]:
            sc = (shown[(node, cap)] or {}).get("scene") or {}
            rec["texts"] = [e.get("text") for e in sc.get("elements", []) if e.get("kind") == "text"][:12]
            if rec["blank"]:
                problems.append(_problem("blank", "%s 的畫面是空白的（只有一種顏色）" % node, node=node, sev="warn"))
        results.append(rec)
    ok = not any(p["sev"] == "error" for p in problems)
    return {"ok": ok, "app": app, "state": state, "problems": problems, "screens": results, "logs": logs[-8:],
            "seconds": round(time.monotonic() - t_start, 1)}


def lines(res):
    """給人（和 agent）看的摘要。"""
    out = []
    out.append("小專案 %s：%s" % (res["app"], {"running": "執行中", "failed": "出錯了", "waiting": "等能力上線", "stopped": "已停止"}.get(res["state"], res["state"])))
    for s in res["screens"]:
        if s.get("png"):
            out.append("  %s（%d×%d）：%s 已存 %s，節點即時讀回，身分%s，sha256 %s…%s" % (
                s["node"], s["width"], s["height"], "有畫面" if s["shown"] else "沒有畫過",
                s["png"], "對得上" if s.get("identity_ok") else "對不上", s["sha256"][:12],
                ("；文字：" + "、".join(t for t in s.get("texts", []) if t)) if s.get("texts") else ""))
        else:
            out.append("  %s：讀不回畫面（%s）" % (s["node"], s.get("error")))
    for p in res["problems"]:
        out.append("  %s %s" % ("問題" if p["sev"] == "error" else "注意", p["text"]))
        if p.get("outline"):
            out.append("    輪廓圖（紅框是出錯的元素）：%s" % p["outline"])
        for e in p.get("elements", []):
            out.append("    第 %d 個元素（%s）%s%s" % (e["n"], e["kind"], e["reason"], "「%s」" % e["text"] if e.get("text") else ""))
    for lg in res.get("logs", []):
        out.append("  app 的紀錄：" + lg)
    out.append("結論：" + ("通過（模擬節點讀回，不是真機）" if res["ok"] else "沒通過，修好再跑一次"))
    return out
