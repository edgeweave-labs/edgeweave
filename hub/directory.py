"""能力池目錄：合併各節點的宣告，可用種類＋規格條件查詢。"""
from contract import cbor
from hub import hostrender
from hub.msg import too_large

NODE_BYTES = 64 * 1024            # what one device may take of the directory: the largest declarations today are a few kB
HEAD_BYTES = 32                   # {"rev": …, "nodes": […]} around the devices


def offered_spec(kind, spec):
    """The spec an app gets: the declared one, except that a screen that draws only images is offered with the host renderer's abilities (the Hub draws for it)."""
    return hostrender.render_spec(spec) if kind == "display.scene" and hostrender.image_only(spec) else spec


def view_only(kind, methods):
    """A screen that can be read back and not drawn on: its declaration lists methods, and `show` is not one of them. The device draws its own pages there, so it is
    no place for an app. (A description from the library lists no methods: nothing is known, and nothing is refused.)"""
    return kind == "display.scene" and bool(methods) and "show" not in methods


class CapRef:
    """池子裡的一個能力。app 的 weave.need() 拿到的就是這個的包裝。"""

    def __init__(self, node_id, node_name, board, decl):
        self.node_id, self.node_name, self.board = node_id, node_name, board
        self.id, self.kind = decl["id"], decl["kind"]
        self.device_spec, self.data, self.methods = decl["spec"], decl["data"], decl["methods"]
        self.spec = offered_spec(self.kind, self.device_spec)          # what an app draws for; device_spec is what the device declared


def match_where(spec, where):
    """where：欄位 → 值；值是 dict 時支援 min／max／has。全部符合才算。"""
    for field, cond in (where or {}).items():
        if field not in spec:
            return False
        v = spec[field]
        if isinstance(cond, dict):
            for op, arg in cond.items():
                if op == "min" and not (isinstance(v, (int, float)) and v >= arg):
                    return False
                elif op == "max" and not (isinstance(v, (int, float)) and v <= arg):
                    return False
                elif op == "has" and not (isinstance(v, list) and arg in v):
                    return False
                elif op not in ("min", "max", "has"):
                    raise ValueError("不認得的條件 %s（只有 min／max／has）" % op)
        elif v != cond:
            return False
    return True


def _entry(node_id, n):
    return {"node_id": node_id, "name": n["name"], "board": n["board"], "boot_id": n["boot_id"], "caps": n["caps"]}


class Directory:
    """max_bytes: how long the snapshot may get, because it goes to every subscriber in one message; None = no limit. Whoever adds a device asks `no_room` first."""

    def __init__(self, max_bytes=None):
        self.nodes = {}      # node_id -> {"name", "board", "caps": [decl], "boot_id"}
        self.sizes = {}      # node_id -> how many bytes of the snapshot it takes
        self.max_bytes = max_bytes
        self.rev = 0

    def no_room(self, node_id, name, board, caps, boot_id=""):
        """Why this device cannot be in the directory with this declaration (it takes the place of its old one); None when it can."""
        if self.max_bytes is None:
            return None
        size = len(cbor.dumps(_entry(node_id, {"name": name, "board": board, "caps": caps, "boot_id": boot_id})))
        if size > NODE_BYTES:
            return too_large(size, NODE_BYTES)
        total = HEAD_BYTES + size + sum(s for i, s in self.sizes.items() if i != node_id)
        return too_large(total, self.max_bytes) + ": the list of all devices is full" if total > self.max_bytes else None

    def set_node(self, node_id, name, board, caps, boot_id=""):
        self.nodes[node_id] = {"name": name, "board": board, "caps": caps, "boot_id": boot_id}
        self.sizes[node_id] = len(cbor.dumps(_entry(node_id, self.nodes[node_id])))
        self.rev += 1

    def remove_node(self, node_id):
        if node_id in self.nodes:
            del self.nodes[node_id], self.sizes[node_id]
            self.rev += 1
            return True
        return False

    def query(self, kind=None, where=None, node=None):
        out = []
        for node_id in sorted(self.nodes):
            n = self.nodes[node_id]
            if node is not None and node not in (n["name"], node_id):
                continue
            for decl in n["caps"]:
                if kind is not None and (decl["kind"] != kind or view_only(kind, decl["methods"])):
                    continue
                ref = CapRef(node_id, n["name"], n["board"], decl)
                if match_where(ref.spec, where):
                    out.append(ref)
        return out

    def find_node(self, ref):
        """ref 是名稱或 node_id（整數或 0x 開頭字串）。"""
        if isinstance(ref, str) and ref.startswith("0x"):
            try:
                ref = int(ref, 16)
            except ValueError:
                pass
        for node_id, n in self.nodes.items():
            if ref == node_id or ref == n["name"]:
                return node_id
        return None

    def snapshot(self):
        return {"rev": self.rev, "nodes": [_entry(i, n) for i, n in sorted(self.nodes.items())]}
