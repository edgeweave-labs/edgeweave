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


_services = {}          # model id -> is_service; asked for every request of an app that is tried out


def is_service(model_id):
    """Whether a model is a service of this computer (chip = "host"), not a device. A model that the library does not have is none, and is asked for again the next time."""
    if not model_id:
        return False
    if model_id not in _services:
        try:
            _services[model_id] = load_model(model_id).get("chip") == "host"
        except (OSError, ValueError):
            return False
    return _services[model_id]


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
    return p if p.exists() else _path_of_id(ref)


def _path_of_id(board_id):
    tried = []
    for d, origin in sources.board_sources():
        q = boardlib.file_for(d, board_id, origin)
        tried.append(str(d / (board_id + ".toml")))
        if q is not None:
            return q
    raise FileNotFoundError("找不到板子描述：%s（找過 %s）" % (board_id, "、".join(tried)))


def load_board(ref):
    """ref: as in board_path(), for what somebody typed on this computer."""
    return _read(board_path(ref))


def load_model(board_id):
    """The model with this id. For an id that a device reported or a page sent: it is looked up in the library and never opened as a path."""
    return _read(_path_of_id(board_id))


def _read(path):
    with open(path, "rb") as f:
        b = tomllib.load(f)
    for k in ("id", "capability"):
        if k not in b:
            raise ValueError("板子描述缺少 %s" % k)
    return b
