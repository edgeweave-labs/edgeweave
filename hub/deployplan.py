"""上線的規劃：小專案的 needs 對到哪些能力、哪些裝置符合、會佔用哪些能力、用到哪幾類權限。純函式，沒有 I/O。

綁定規則（正式場和模擬檢查共用同一份，所以不會「檢查時綁得到、上線時綁不到」）：
- count＝all 的需求：只綁在「這次上線的裝置」上的能力（不會去搶正式場裡別的裝置的螢幕）。
- count＝one 的需求：優先用上線裝置自己的；它沒有才去能力池找別的提供者（例如主機服務節點上的服務、別台的溫度計）。
- 一台裝置的「控制輸出」類能力（螢幕、LED、喇叭、睡眠控制）同時只給一個小專案用；讀數據的不獨佔。
"""
import contract
from hub.directory import CapRef, match_where

LABELS = {
    "display.scene": "螢幕", "display.backlight": "背光", "input.button": "按鈕", "input.touch": "觸控", "sense.temperature": "溫度計",
    "sense.humidity": "濕度計", "sense.battery": "電量計", "actuator.led": "LED", "audio.tone": "喇叭",
    "node.sleep": "睡眠控制", "raster.text": "中文排版", "photo.library": "照片資料夾", "host.actions": "主機動作", "ha.entity": "Home Assistant", "ha.control": "Home Assistant 控制", "host.status": "主機狀態", "ai.llm": "LLM",
    "net.http": "借網路", "sim.control": "模擬控制",
}
KIND_LABELS = {"sim": "模擬節點", "fw-host": "Linux 版 C 節點，不是真機", "device": "真裝置", "unknown": "未登記的節點"}
REAL_KINDS = {"device"}


def label(kind):
    if kind in LABELS:
        return LABELS[kind]
    return contract.load()["capabilities"].get(kind, {}).get("label") or kind      # 外掛的能力在 contract.toml 自己寫 label


def perm_of(kind):
    return contract.load()["capabilities"][kind]["permission"]


def perm_labels():
    return dict(contract.load()["permissions"])


def perms_used(spec):
    """這個小專案用到的權限類別（依契約順序）。needs 裡每一種能力各屬於一類。"""
    c = contract.load()
    used = {c["capabilities"][n["kind"]]["permission"] for n in spec["needs"].values()}
    return [p for p in c["permissions"] if p in used]


def describe_where(where):
    parts = []
    for field, cond in (where or {}).items():
        if isinstance(cond, dict):
            for op, arg in cond.items():
                parts.append({"min": "%s ≥ %s", "max": "%s ≤ %s", "has": "%s 含 %s"}.get(op, "%s %s %s") % (field, arg))
        else:
            parts.append("%s ＝ %s" % (field, cond))
    return "、".join(parts)


class Known:
    """一個能力（可能在離線或睡覺的節點上）。欄位同 directory.CapRef，多一個 online。"""

    def __new__(cls, node_id, node_name, board, decl, online):
        ref = CapRef(node_id, node_name, board, decl)
        ref.online = online
        return ref


def query(caps, kind, where):
    out = [c for c in caps if c.kind == kind and match_where(c.spec, where)]
    out.sort(key=lambda c: (c.node_id, c.id))
    return out


def select_caps(need, found, targets):
    """found 已依 (node_id, id) 排序。見模組開頭的綁定規則。"""
    on = [c for c in found if c.node_name in targets]
    if need["count"] == "all":
        return on
    return on or found


def plan(spec, targets, caps):
    """每個 need 會綁到哪些能力。caps：Known 清單。上線裝置用「知道的能力」（睡覺或離線也算），其他節點只算在線的。"""
    targets = set(targets)
    avail = [c for c in caps if c.node_name in targets or c.online]
    out = []
    for name, n in spec["needs"].items():
        try:
            found = query(avail, n["kind"], n["where"])
        except ValueError as e:
            out.append({"name": name, "kind": n["kind"], "count": n["count"], "optional": n["optional"], "bound": [],
                        "borrowed": [], "missing": True, "why": "where 不合法：%s" % e})
            continue
        chosen = select_caps(n, found, targets)
        if n["count"] == "one":
            chosen = chosen[:1]
        out.append({"name": name, "kind": n["kind"], "count": n["count"], "optional": n["optional"], "bound": chosen,
                    "borrowed": [c for c in chosen if c.node_name not in targets],
                    "missing": not chosen and not n["optional"], "why": None})
    return out


def claims(pl):
    """這份規劃會獨佔的能力：[(節點名, 能力 id, 種類)]。只有「控制輸出」類獨佔。"""
    seen, out = set(), []
    for item in pl:
        for c in item["bound"]:
            if perm_of(c.kind) == "control" and (c.node_name, c.id) not in seen:
                seen.add((c.node_name, c.id))
                out.append((c.node_name, c.id, c.kind))
    return out


def lack_text(need, mine_of_kind):
    lab = label(need["kind"])
    if mine_of_kind:
        return "這台的%s規格不符（需要：%s）" % (lab, describe_where(need["where"]) or "—")
    return "這台沒有%s" % lab


def node_fit(spec, node, caps):
    """這台裝置適不適合這個小專案。回傳 (符合與否, [不符合的原因])。
    要求：每個「必要且 count＝all」的需求（例如螢幕）這台自己要有；而且至少有一個需求是這台能供應的。
    count＝one 的必要需求這台沒有沒關係，改向能力池借（借不到是全場問題，由 missing 回報，不算這台的錯）。"""
    mine = [c for c in caps if c.node_name == node]
    reasons, useful = [], False
    for n in spec["needs"].values():
        try:
            ok = query(mine, n["kind"], n["where"])
        except ValueError:
            ok = []
        if ok:
            useful = True
        elif not n["optional"] and n["count"] == "all":
            reasons.append(lack_text(n, [c for c in mine if c.kind == n["kind"]]))
    if not reasons and not useful:
        reasons.append("這台沒有這個小專案用得到的能力")
    return not reasons, reasons


def missing_needs(pl):
    """必要卻整個正式場都找不到的 count＝one 需求（count＝all 的要「這台自己有」，缺了由 node_fit 說明是哪一台的問題）。"""
    out = []
    for item in pl:
        if item["missing"] and (item["count"] == "one" or item["why"]):
            out.append({"need": item["name"], "kind": item["kind"], "label": label(item["kind"]),
                        "reason": item["why"] or "能力池裡現在沒有%s的提供者" % label(item["kind"])})
    return out


def cap_name(c):
    return "%s/%s" % (c.node_name, c.id)
