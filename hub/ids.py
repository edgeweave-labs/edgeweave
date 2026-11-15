"""node_id：BorrowLink 規定每個 endpoint 有一個非零 64-bit id（PROTOCOL.md §5.2）。
假節點沒有 provisioning，所以由名稱決定性地算出來；真節點是燒錄時產生並持久化。"""
import hashlib

HUB_NAME = "hub"


def node_id_for(name):
    d = hashlib.sha256(("edgeweave:node:" + name).encode("utf-8")).digest()
    v = int.from_bytes(d[:8], "big")
    return v or 1


def fmt_id(node_id):
    return "0x%016x" % node_id
