"""把能力池／規格寫成白話。"""
import contract
from cli.lang import T


def spec_text(kind, spec):
    if kind == "display.scene":
        return T("cli.describe.screen", w=spec["width"], h=spec["height"], n=len(spec["palette"]), palette=T("cli.list_sep").join(spec["palette"]),
                 tiers="/".join(spec["font_tiers"]) or T("cli.describe.images_only", n=spec.get("max_image_bytes") or 0), refresh=T("cli.describe.refresh_fast" if spec["refresh"] == "fast" else "cli.describe.refresh_slow"),
                 sleepy=T("cli.describe.sleepy") if spec["sleepy"] else "", emissive=T("cli.describe.emissive") if spec.get("emissive") else "")
    if kind == "display.backlight":
        return T("cli.describe.backlight", n=spec["min_level"])
    if kind == "input.touch":
        return "%d×%d" % (spec["width"], spec["height"])
    if kind == "input.button":
        return T("cli.describe.button", label=spec["label"])
    if kind == "host.actions":
        return T("cli.describe.host_actions", n=spec["refresh_seconds"])
    if kind == "ha.entity":
        return T("cli.describe.ha_entity")
    if kind == "ha.control":
        return T("cli.describe.ha_control", n=len(spec["callable"]))
    if kind == "host.status":
        return T("cli.describe.host_status")
    if kind == "node.sleep":
        return T("cli.describe.sleep", deep=T("cli.describe.sleep_deep" if spec["deep"] else "cli.describe.sleep_log"))
    cdef = contract.load()["capabilities"].get(kind)             # 外掛的能力：用它在 contract.toml 寫的 summary
    return cdef["summary"].split("。")[0] if cdef and kind not in contract.base()["capabilities"] else ""


def pool_lines(directory):
    nodes = directory["nodes"]
    lines = [T("cli.describe.pool", n=len(nodes), rev=directory["rev"])]
    for n in nodes:
        lines.append(T("cli.describe.device", name=n["name"], board=n["board"], boot=n["boot_id"]))
        for c in n["caps"]:
            extra = spec_text(c["kind"], c["spec"])
            data = T("cli.describe.data") + T("cli.list_sep").join("%s@0x%04x" % (k, v) for k, v in c["data"].items()) if c["data"] else ""
            lines.append(("    %-8s %-18s %s" % (c["id"], c["kind"], T("cli.semi").join(x for x in (extra, data) if x))).rstrip())
    if not nodes:
        lines.append(T("cli.describe.no_devices"))
    return lines
