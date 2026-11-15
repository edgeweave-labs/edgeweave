"""把能力池／規格寫成白話。"""


def spec_text(kind, spec):
    if kind == "display.scene":
        return "%d×%d，%d 色（%s），字級 %s，%s刷新%s" % (
            spec["width"], spec["height"], len(spec["palette"]), "、".join(spec["palette"]),
            "/".join(spec["font_tiers"]), "快速" if spec["refresh"] == "fast" else "整頁慢速",
            "，會睡覺" if spec["sleepy"] else "")
    if kind == "input.touch":
        return "%d×%d" % (spec["width"], spec["height"])
    if kind == "input.button":
        return "按鈕「%s」" % spec["label"]
    return ""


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
