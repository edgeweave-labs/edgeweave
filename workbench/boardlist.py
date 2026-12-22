"""The models the workbench offers (add a simulated device, the pages that name a model): id, name and a summary of the screen."""
import contract
from contract import boardlib
from plugins.library import load_board


def screen_spec(board):
    caps = [c for c in board["capability"] if c["kind"] == "display.scene"]
    if not caps:
        return None, None
    cdef = contract.load()["capabilities"]["display.scene"]
    return caps[0], contract.checker().fields(cdef["spec"], caps[0]["spec"], "spec")


def board_list(boards_dir):
    """boards/ 裡每一塊板子：id、名稱、有沒有螢幕、規格摘要、來源。boards_dir 可以是一個資料夾或資料夾清單（本體、外掛）。"""
    out = []
    dirs = boards_dir if isinstance(boards_dir, (list, tuple)) else [boards_dir]
    for p in sorted(q for d in dirs for q in boardlib.board_files(d)):
        try:
            b = load_board(p)
        except (ValueError, OSError):
            continue
        cap, spec = screen_spec(b)
        out.append({"id": b["id"], "name": b.get("name", b["id"]), "chip": b.get("chip", ""),
                    "screen": {"width": spec["width"], "height": spec["height"], "palette": list(spec["palette"]),
                               "refresh": spec["refresh"]} if spec else None,
                    "caps": [c["kind"] for c in b["capability"]], "source": b.get("source", "")})
    return out
