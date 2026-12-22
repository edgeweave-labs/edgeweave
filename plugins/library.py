"""The model library bound to the platform's folders. `contract/boardlib.py` (SDK) does the work and takes the folders as an argument;
this module passes the platform's: boards/, each plugin's and my models (plugins/sources.board_sources), and writes into the
`boards_dir` setting. Everything in the platform that lists, reads, imports or verifies a model goes through here."""
import tomllib
from pathlib import Path

import plugins
from contract import boardlib
from plugins import sources


def list_models():
    return boardlib.list_models(sources.board_sources())


def service_kinds():
    """The capability kinds a service of the computer can lend to an app (the models with chip = "host"), whether one is running now or not."""
    return {k for m in list_models() if m["chip"] == "host" and not m["shadowed"] for k in m["capability_kinds"]}


def origin_of(path):
    return boardlib.origin_of(path, sources.board_sources())


def find_model(model_id):
    return boardlib.find_model(model_id, sources.board_sources())


def import_text(text, model_id=None, force=False, trust_status=False):
    return boardlib.import_text(text, sources.board_sources(), plugins.boards_dir(), model_id, force, trust_status)


def verify(model_id):
    return boardlib.verify(model_id, sources.board_sources())


def board_path(ref):
    """ref is a file path or a board id (boards/<id>.toml in the core, then in each plugin)."""
    p = Path(ref)
    if p.exists():
        return p
    tried = []
    for d in sources.board_dirs():
        q = boardlib.file_for(d, ref)
        tried.append(str(d / (ref + ".toml")))
        if q is not None:
            return q
    raise FileNotFoundError("找不到板子描述：%s（找過 %s）" % (ref, "、".join(tried)))


def load_board(ref):
    with open(board_path(ref), "rb") as f:
        b = tomllib.load(f)
    for k in ("id", "capability"):
        if k not in b:
            raise ValueError("板子描述缺少 %s" % k)
    return b
