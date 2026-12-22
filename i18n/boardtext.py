"""Words for the model library: a board-profile problem or a library refusal -> a sentence in the reader's language.

The SDK side (contract/boardprofile.py, contract/boardlib.py) only returns codes and parameters: a problem is
{path, code, params} and a refusal is a `LibraryError` with a `code` and `params`. The catalog keys are
`board.problem.<code>`, `board.type.<word>` and `board.err.<code>` (i18n/<lang>/boards.json).
"""
import i18n


def explain(p, lang="en"):
    """One plain sentence for a problem, in `lang` (catalog key board.problem.<code>)."""
    params = dict(p.get("params", {}))
    words = {"type": ("expected", "got"), "bad_value": ("expected",), "bad_spec_value": ("expected",)}.get(p["code"], ())
    for k in words:                                   # type words ("integer", "object"...) are shown in the reader's language
        if isinstance(params.get(k), str):
            params[k] = " / ".join(i18n.t("board.type." + w, lang) if ("board.type." + w) in i18n.catalog("en") else w
                                   for w in params[k].split(" / "))
    return i18n.t("board.problem." + p["code"], lang, **params)


def explain_all(problems, lang="en"):
    """[{path, code, reason}] for a UI or a JSON consumer."""
    return [{"path": p["path"], "code": p["code"], "reason": explain(p, lang)} for p in problems]


def where(path, lang="en"):
    return path or i18n.t("board.problem.whole_file", lang)


def error_dict(err, lang="en"):
    """{code, message, problems} of a `boardlib.LibraryError`, in `lang`."""
    return {"code": err.code, "message": i18n.text(i18n.Tr("board.err." + err.code, **err.params), lang),
            "problems": explain_all(err.problems, lang)}
