"""ui.widget 的模擬提供者核心：首頁的小工具快照（SPEC-METALIO §11-10）。

裝置上的提供者是 firmware/ew_system/prov_widget.c（可攜 C）；這裡是模擬節點的版本，只收 Hub 上的 app 發布的快照（publish、clear），
驗證規則和 C 版一致：size 要是 small／wide、場景裡每個元素都要落在格子裡（超出整份拒絕並指出第幾個）、元素數與大小有上限。
list／get／place／reset 只給裝置自己的系統 app，不經網路，模擬節點也不提供。
"""
from contract import cbor

CELL_W = {"small": 214, "wide": 440}
H_SMALL, H_WIDE, H_WIDE_MAX = 120, 100, 160
MAX_ELEMS = 40
MAX_BYTES = 16384        # 一張快照（場景 CBOR）上限


def check(size, scene, h=None):
    """通過回 None，否則回錯誤字串。"""
    if size not in CELL_W:
        return "bad_args: size 要是 small 或 wide"
    if not isinstance(scene, dict) or not isinstance(scene.get("elements"), list):
        return "bad_args: scene 的形狀不對"
    if len(cbor.dumps(scene)) > MAX_BYTES:
        return "too_large: 一張小工具快照最多 16 KB"
    cw = CELL_W[size]
    if size == "small":
        ch = H_SMALL
    else:
        ch = h if h else H_WIDE
        if ch > H_WIDE_MAX:
            return "bad_args: wide 的 h 最高 160"
    els = scene["elements"]
    if len(els) > MAX_ELEMS:
        return "out_of_cell: 第 %d 個元素超出格子（%d×%d）" % (MAX_ELEMS + 1, cw, ch)
    for i, e in enumerate(els, 1):
        kind = e.get("kind")
        if kind in ("rect", "mask", "image"):
            ok = all(isinstance(e.get(k), int) for k in "xywh") and e["x"] >= 0 and e["y"] >= 0 and e["w"] > 0 and e["h"] > 0 \
                and e["x"] + e["w"] <= cw and e["y"] + e["h"] <= ch
        elif kind == "text":
            ok = isinstance(e.get("x"), int) and isinstance(e.get("y"), int) and 0 <= e["x"] < cw and 0 <= e["y"] < ch
        elif kind == "polyline":
            pts = e.get("points") or []
            ok = all(isinstance(v, int) and 0 <= v < (cw if j % 2 == 0 else ch) for j, v in enumerate(pts))
        else:
            ok = False
        if not ok:
            return "out_of_cell: 第 %d 個元素超出格子（%d×%d）" % (i, cw, ch)
    return None
