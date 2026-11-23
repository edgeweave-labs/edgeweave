"""vibe 小專案的處理狀態（給 `bin/weave vibe status` 和 --json 用）。

讀 <工作區>/<名稱>/.vibe/ 的檔案，和工作台看到的是同一份（meta、對話、版本、待辦）。
注意兩點誠實的限制：
- 排隊佇列在工作台行程的記憶體裡，檔案看不到；這裡的「排隊中」是從對話紀錄推的（有 round、還沒結果、比已開始的輪數大）。
- 狀態是 running／queued 但工作台沒在跑時，是上次留下的；這時顯示成「已停止」並註明。
"""
from vibe.store import Store

STATUS_ZH = {"idle": "閒置", "running": "處理中", "queued": "排隊中", "waiting": "等你選",
             "failed": "沒成功", "needs_platform": "需要平台先支援", "stopped": "已停止"}
STALE = {"running", "queued"}       # 檔案裡留下這兩個，但沒有工作台行程在跑時，當成已停止


def info(root, name):
    """回傳這個小專案的處理狀態（純讀檔案，不碰 Hub、不開工作台）。"""
    st = Store(root, name)
    if not st.exists():
        raise ValueError("沒有這個小專案：%s" % name)
    meta = st.meta
    raw = meta.get("status", "idle")
    stale = raw in STALE
    status = "stopped" if stale else (raw or "idle")
    chat = st.chat
    users = [e for e in chat if e.get("kind") == "user"]
    results = [e for e in chat if e.get("kind") == "result"]
    rounds = meta.get("rounds", 0) or 0
    done = {e.get("round") for e in results if e.get("round") is not None}
    # 排隊中：已經有 round（新紀錄才有）、還沒結果、比已開始的輪數大
    waiting = [{"text": u.get("text", ""), "round": u.get("round")}
               for u in users if u.get("round") is not None and u.get("round") not in done and u.get("round") > rounds]
    steps = [{"round": e.get("round"), "text": e.get("text", ""), "lvl": e.get("lvl", "info"), "t": e.get("t")}
             for e in chat if e.get("kind") == "step" and e.get("main")]
    last_result = results[-1] if results else None
    return {
        "name": name, "title": meta.get("title") or name, "status": status, "stale": stale,
        "round": rounds, "queued_file": len(waiting),
        "sentence": meta.get("sentence"), "updated": meta.get("updated"),
        "versions": len(st.versions), "needs": len(st.needs()),
        "last_user": ({"text": users[-1].get("text", ""), "round": users[-1].get("round")}
                      if users else None),
        "last_result": ({"round": last_result.get("round"), "status": last_result.get("status"),
                         "text": last_result.get("text", ""), "seconds": last_result.get("seconds"),
                         "cost_usd": last_result.get("cost_usd"), "turns": last_result.get("turns")}
                        if last_result else None),
        "waiting": waiting,
        "recent_steps": steps[-8:],
    }


def lines(d):
    """給人看的摘要（Report.say 用）。"""
    out = ["小專案 %s（%s）" % (d["name"], d["title"])]
    st = STATUS_ZH.get(d["status"], d["status"])
    if d["status"] in ("running", "queued"):
        st += "（第 %d 輪）" % d["round"] if d["round"] else ""
    if d["stale"]:
        st += "（工作台沒在跑，這是上次留下的）"
    out.append("狀態：" + st)
    if d["last_user"]:
        r = d["last_user"].get("round")
        out.append("最近一句話：%s%s" % ("「" + d["last_user"]["text"] + "」", "（第 %d 輪）" % r if r else ""))
    for w in d["waiting"]:
        out.append("排隊中：第 %d 輪「%s」" % (w["round"], w["text"]))
    if d["last_result"]:
        r = d["last_result"]
        meta = []
        if r.get("seconds") is not None:
            meta.append("%s 秒" % r["seconds"])
        if r.get("cost_usd"):
            meta.append("US$%.2f" % r["cost_usd"])
        if r.get("turns"):
            meta.append("%s 個回合" % r["turns"])
        tail = ("（" + "、".join(meta) + "）") if meta else ""
        if r["status"] == "ok":
            out.append("上一輪結果：完成%s" % tail)
        else:
            out.append("上一輪結果：%s%s" % (r["text"] or r["status"], tail))
    for s in d["recent_steps"]:
        out.append("  第 %s 輪・%s" % (s.get("round"), s.get("text", "")))
    out.append("版本：共 %d 版；平台待辦：%d 條" % (d["versions"], d["needs"]))
    return out
