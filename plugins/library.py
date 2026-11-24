"""The model library bound to the platform's folders. `contract/boardlib.py` (SDK) does the work and takes the folders as an argument;
this module passes the platform's: boards/, each plugin's and my models (plugins/sources.board_sources), and writes into the
`boards_dir` setting. Everything in the platform that lists, reads, imports or verifies a model goes through here."""
import plugins
from contract import boardlib
from plugins import sources


def list_models():
    return boardlib.list_models(sources.board_sources())


def origin_of(path):
    return boardlib.origin_of(path, sources.board_sources())


def find_model(model_id):
    return boardlib.find_model(model_id, sources.board_sources())


def import_text(text, model_id=None, force=False, trust_status=False):
    return boardlib.import_text(text, sources.board_sources(), plugins.boards_dir(), model_id, force, trust_status)


def verify(model_id):
    return boardlib.verify(model_id, sources.board_sources())
