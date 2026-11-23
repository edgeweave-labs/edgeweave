"""把能力池／規格寫成白話。"""
import contract


def spec_text(kind, spec):
    if kind == "display.scene":
        return "%d×%d，%d 色（%s），字級 %s，%s刷新%s" % (
            spec["width"], spec["height"], len(spec["palette"]), "、".join(spec["palette"]),
            "/".join(spec["font_tiers"]), "快速" if spec["refresh"] == "fast" else "整頁慢速",
            "，會睡覺" if spec["sleepy"] else "") + ("，自己發光" if spec.get("emissive") else "")
    if kind == "display.backlight":
        return "亮度 %d 到 100" % spec["min_level"]
    if kind == "input.touch":
        return "%d×%d" % (spec["width"], spec["height"])
    if kind == "input.button":
        return "按鈕「%s」" % spec["label"]
    if kind == "host.actions":
        return "主機動作目錄（設定檔定義，只能傳 id），狀態最多每 %d 秒重讀" % spec["refresh_seconds"]
    if kind == "ha.entity":
        return "Home Assistant 的實體：讀狀態、訂閱變化（唯讀；憑證不給 app）"
    if kind == "ha.control":
        return "Home Assistant 的控制：呼叫服務（只有設定檔白名單內的實體，目前 %d 個；憑證不給 app）" % len(spec["callable"])
    if kind == "host.status":
        return "主機的 CPU、記憶體、功耗、溫度與 Hub 已上線多久（讀 /proc 與 hwmon，唯讀）"
    if kind == "node.sleep":
        return "會記下「下次什麼時候再來」；%s" % ("收到提示後真的深度睡眠" if spec["deep"] else "只記錄，不真的睡")
    cdef = contract.load()["capabilities"].get(kind)             # 外掛的能力：用它在 contract.toml 寫的 summary
    return cdef["summary"].split("。")[0] if cdef and kind not in contract.base()["capabilities"] else ""


def pool_lines(directory):
    nodes = directory["nodes"]
    lines = ["能力池：%d 個節點（目錄第 %d 版）" % (len(nodes), directory["rev"])]
    for n in nodes:
        lines.append("- %s（板子 %s；開機編號 %s）" % (n["name"], n["board"], n["boot_id"]))
        for c in n["caps"]:
            extra = spec_text(c["kind"], c["spec"])
            data = "數據點 " + "、".join("%s@0x%04x" % (k, v) for k, v in c["data"].items()) if c["data"] else ""
            lines.append(("    %-8s %-18s %s" % (c["id"], c["kind"], "；".join(x for x in (extra, data) if x))).rstrip())
    if not nodes:
        lines.append("（目前沒有節點）")
    return lines
