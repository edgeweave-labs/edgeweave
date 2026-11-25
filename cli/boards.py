"""weave board list | validate | import | verify | generate: the model library from the command line (library code: contract/boardlib.py;
`generate` is the AI research of boardai/).

Text comes from the catalog (i18n/<lang>/boards.json, keys cli.board.* and board.*); the language follows EDGEWEAVE_LANG / LC_ALL / LANG.
Exit codes: 0 done, 1 the file or model has problems (validate, import, verify) or the AI could not make a model (generate), 2 could not run
(bad arguments, no such model, no link, no AI program).
"""
import json
import sys
from pathlib import Path

import i18n
import plugins
from cli import modelfetch
from contract import boardlib, boardprofile as bp
from i18n import boardtext
from plugins import library, sources


def _t(key, **params):
    return i18n.t(key, i18n.cli_lang(), **params)


def _origin_label(origin):
    if origin.startswith("plugin:"):
        return _t("board.origin.plugin", id=origin[7:])
    if origin.startswith("pack:"):
        return _t("board.origin.pack", name=origin[5:])
    return _t("board.origin." + origin)


def add_parser(sub):
    p = sub.add_parser("board", help=_t("cli.board.help"))
    bs = p.add_subparsers(dest="board_cmd", required=True)

    def mk(name):
        q = bs.add_parser(name, help=_t("cli.board.help." + name))
        q.add_argument("--json", action="store_true", default=__import__("argparse").SUPPRESS, help=_t("cli.board.arg.json"))
        return q
    mk("list")
    q = mk("validate")
    q.add_argument("file", help=_t("cli.board.arg.file"))
    q = mk("import")
    q.add_argument("source", help=_t("cli.board.arg.source"))
    q.add_argument("--id", default=None, help=_t("cli.board.arg.id"))
    q.add_argument("--force", action="store_true", help=_t("cli.board.arg.force"))
    q.add_argument("--trust-status", action="store_true", help=_t("cli.board.arg.trust_status"))
    q = mk("verify")
    q.add_argument("id", help=_t("cli.board.arg.model_id"))
    q = mk("generate")
    q.add_argument("items", nargs="*", help=_t("cli.board.arg.gen_items"))
    q.add_argument("--name", default=None, help=_t("cli.board.arg.gen_name"))
    q.add_argument("--file", action="append", default=[], metavar="FILE", help=_t("cli.board.arg.gen_file"))
    q.add_argument("--id", default=None, help=_t("cli.board.arg.gen_id"))
    q.add_argument("--keep-work", action="store_true", help=_t("cli.board.arg.gen_keep"))
    return p


def _out(a, data, lines, err=False):
    if getattr(a, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2), file=sys.stderr if err else sys.stdout)
    else:
        for line in lines:
            print(line, file=sys.stderr if err else sys.stdout)


def _refuse(a, e, code=1):
    lang = i18n.cli_lang()
    d = boardtext.error_dict(e, lang)
    lines = [_t("cli.board.error", message=d["message"])]
    lines += [_t("cli.board.validate.line", where=boardtext.where(x["path"], lang), reason=x["reason"]) for x in d["problems"]]
    _out(a, {"ok": False, **d}, lines, err=True)
    return code


def run(a):
    cmd = a.board_cmd
    try:
        return {"list": cmd_list, "validate": cmd_validate, "import": cmd_import, "verify": cmd_verify, "generate": cmd_generate}[cmd](a)
    except boardlib.LibraryError as e:
        return _refuse(a, e, 2 if e.code in ("not_found", "url_refused", "url_failed", "not_text", "too_big", "bad_id") else 1)


def cmd_list(a):
    rows = library.list_models()
    mine = [r for r in rows if r["origin"] == sources.MINE]
    folder = plugins.boards_dir()
    if getattr(a, "json", False):
        _out(a, {"ok": True, "models": rows, "boards_dir": str(folder)}, [])
        return 0
    if not rows:
        print(_t("cli.board.list.none"))
        return 0
    w = max(len(r["id"]) for r in rows) + 2
    cols = [_t("cli.board.list.col." + k) for k in ("id", "name", "origin", "status", "todo")]
    wo = max([14] + [len(_origin_label(r["origin"])) for r in rows]) + 1      # "Board pack: <name>" is longer than the other origins
    print("%-*s %-32s %-*s %-9s %s" % (w, cols[0], cols[1], wo, cols[2], cols[3], cols[4]))
    for r in rows:
        todo = _t("cli.board.list.row_todo", n=r["todo_count"]) if r["todo_count"] else ""
        if not r["valid"]:
            todo = (todo + "  " if todo else "") + _t("cli.board.list.invalid")
        print("%-*s %-32s %-*s %-9s %s" % (w, r["id"], r["name"][:32], wo, _origin_label(r["origin"]), _t("board.status." + r["status"]), todo))
        if r["shadowed"]:
            print(_t("cli.board.list.shadowed", origin=_origin_label(r["shadowed_by"])))
    print(_t("cli.board.list.footer", n=len(rows), mine=len(mine), dir=folder))
    return 0


def cmd_validate(a):
    lang = i18n.cli_lang()
    data, problems = bp.load_and_validate(a.file)
    probs = boardtext.explain_all(problems, lang)
    if problems:
        lines = [_t("cli.board.validate.bad", path=a.file, n=len(problems))]
        lines += [_t("cli.board.validate.line", where=boardtext.where(x["path"], lang), reason=x["reason"]) for x in probs]
        _out(a, {"ok": False, "file": a.file, "problems": probs}, lines)
        return 1
    status = bp.effective_status(data, library.origin_of(a.file))
    todo = len(data.get("todo") or [])
    lines = [_t("cli.board.validate.ok", path=a.file, id=data["id"], status=_t("board.status." + status))]
    if todo:
        lines.append(_t("cli.board.validate.ok_todo", n=todo))
    _out(a, {"ok": True, "file": a.file, "id": data["id"], "status": status, "todo_count": todo, "problems": []}, lines)
    return 0


def cmd_import(a):
    src = a.source
    if src.lower().startswith(("http://", "https://")):
        text = modelfetch.fetch_text(src)
    elif "://" in src:
        raise boardlib.LibraryError("url_refused")                       # file://, ftp://, ...: only http(s)
    else:
        try:
            raw = Path(src).expanduser().read_bytes()
        except OSError as e:
            raise boardlib.LibraryError("url_failed", detail=str(e)) from None
        if len(raw) > boardlib.MAX_BYTES:
            raise boardlib.LibraryError("too_big", kb=boardlib.MAX_BYTES // 1024)
        text = raw
    r = library.import_text(text, a.id, a.force, a.trust_status)
    lines = [_t("cli.board.import.replaced" if r["replaced"] else "cli.board.import.ok", id=r["id"], path=r["path"])]
    if r["status"] == "draft":
        lines.append(_t("cli.board.import.next", n=r["todo_count"], id=r["id"]) if r["todo_count"] else _t("cli.board.import.next_clean", id=r["id"]))
    _out(a, {"ok": True, **r}, lines)
    return 0


def cmd_verify(a):
    r = library.verify(a.id)
    _out(a, {"ok": True, **r}, [_t("cli.board.verify.ok", id=r["id"], path=r["path"])])
    return 0


# ---------------------------------------------------------------- generate (AI research, boardai/)

def step_text(ev, lang):
    """One progress event of boardai.research -> a sentence in `lang` (the same words in the workbench: board.gen.step.*)."""
    step = ev["step"]
    if step == "read":
        return i18n.t("board.gen.step.read_file" if ev["what"] == "file" else "board.gen.step.read_url", lang, target=ev["target"])
    if step in ("start", "search", "fix", "done", "prefetch"):
        p = {k: v for k, v in ev.items() if k not in ("step", "t")}
        return i18n.t("board.gen.step." + step, lang, **p)
    return i18n.t("board.gen.step." + step, lang)


def error_text(res, lang):
    return i18n.t("board.gen.err." + res.get("code", "other"), lang, **(res.get("params") or {}))


def render_text(render, lang):
    st = render.get("status")
    if st == "ok":
        return i18n.t("board.gen.render.ok", lang, w=render["width"], h=render["height"])
    if st == "skipped":
        return i18n.t("board.gen.render.skipped", lang)
    key = "board.gen.render.reason." + str(render.get("reason"))
    return i18n.t("board.gen.render.failed", lang, reason=i18n.t(key if key in i18n.catalog("en") else "board.gen.render.reason.other", lang))


def split_items(items, name=None):
    """The positional words: those that look like links are links, the rest (joined) is the name."""
    urls = [x for x in items if "://" in x]               # anything with a scheme is a link; boardai refuses the ones that are not http(s)
    words = [x for x in items if x not in urls]
    return (name or " ".join(words)).strip(), urls


def cmd_generate(a):
    import asyncio

    from boardai import research
    lang = i18n.cli_lang()
    name, urls = split_items(a.items, a.name)
    uploads = []
    for f in a.file:
        try:
            uploads.append((Path(f).name, Path(f).expanduser().read_bytes()))
        except OSError as e:
            return _out(a, {"ok": False, "code": "bad_request", "detail": str(e)}, [_t("cli.board.error", message=str(e))], err=True) or 2
    as_json = getattr(a, "json", False)

    def show(ev):
        if ev["step"] != "failed":
            print(_t("cli.board.gen.progress", t=int(ev["t"]), text=step_text(ev, lang)), file=sys.stderr, flush=True)
    r = research.Research(on_event=show, keep_work=a.keep_work)
    res = asyncio.run(r.run(name, urls, uploads, want_id=a.id))
    if res["ok"]:
        lines = [_t("cli.board.gen.saved", id=res["id"], path=res["path"]), _t("cli.board.gen.docs", n=len(res["docs"])),
                 i18n.t("board.gen.summary" if res["revision"] else "board.gen.summary_norev", lang, revision=res["revision"], sourced=res["sourced"],
                        fields=res["fields"], todo=res["todo_count"], conflicts=res["conflicts"])]
        if res["revision_uncertain"]:
            lines.append(i18n.t("board.gen.revision_note", lang))
        lines.append(render_text(res["render"], lang))
        lines += [_t("cli.board.gen.todo_line", path=p) for p in res["todo"]]
        lines.append(_t("cli.board.gen.next", id=res["id"]))
        if res.get("work"):
            lines.append(res["work"])
        _out(a, res, lines)
        return 0
    lines = [_t("cli.board.gen.failed"), _t("cli.board.error", message=error_text(res, lang))]
    lines += [_t("cli.board.validate.line", where=boardtext.where(x["path"], lang), reason=x["reason"]) for x in boardtext.explain_all(res.get("problems") or [], lang)]
    if res.get("kept_at"):
        lines.append(_t("cli.board.gen.kept", path=res["kept_at"]))
    _out(a, dict(res, problems=boardtext.explain_all(res.get("problems") or [], lang)), lines, err=True)
    return 2 if res["code"] in ("no_input", "bad_url", "url_internal", "too_many_urls", "too_many_files", "bad_file_type", "file_too_big", "no_agent", "bad_name") else 1
