"""The workbench's model library: what /api/models says. Library code is contract/boardlib.py (same rules as `weave board`).

    GET  /api/models            {models: [...], boards_dir, ai_generate: {available}, import_link: {available}}
    GET  /api/models/<id>       {model: {...}}  (fields, screen, capabilities, pins, sources, conflicts, todo, problems)
    POST /api/models/validate   {text}            -> {ok, id, status, todo_count, problems}
    POST /api/models/import     {name, text, id?, force?}  -> {ok, id, status, ...}; a refusal is HTTP 400/409 with
                                {ok: false, error, code, problems: [{path, code, reason}]}
    POST /api/models/import-link  {url}           -> the same answer as import, for a link to a .toml file
    POST /api/models/generate   {name?, urls: [...], files: [{name, data (base64)}], id?}  -> {ok, job}  (AI research, boardai/;
                                one job at a time; the draft is saved by the job itself)
    GET  /api/models/generate/<job>?since=N   {job, status: running|done|failed|stopped, events, next, docs, elapsed, result?}
    POST /api/models/generate/<job>/stop      -> {ok}

Language of every sentence: req.lang (set by the server from ?lang= / X-Weave-Lang / Accept-Language), else those headers here.
"""
import asyncio
import base64
import binascii

import i18n
import plugins
from boardai import research
from cli import modelfetch
from contract import boardlib, boardprofile as bp
from i18n import boardtext
from plugins import library, offers, sources
from workbench.boardjobs import BoardJobs
from workbench.httpd import HttpError, json_response


def lang_of(req):
    lang = getattr(req, "lang", None)
    if lang in i18n.LANGS:
        return lang
    return i18n.pick(req.arg("lang") or req.headers.get("x-weave-lang") or req.headers.get("accept-language"))


def _flatten_pins(pins):
    out = []
    for group, vals in (pins or {}).items():
        items = []
        if isinstance(vals, dict):
            for k, v in vals.items():
                if isinstance(v, dict):
                    items += [{"name": "%s.%s" % (k, kk), "value": vv} for kk, vv in v.items()]
                else:
                    items.append({"name": k, "value": v})
        out.append({"group": group, "items": items})
    return out


def _conflicts(data):
    out = []
    for c in data.get("conflicts") or []:
        if isinstance(c, dict) and isinstance(c.get("field"), str):
            out.append({"field": c["field"], "claims": [{"doc": x.get("doc", ""), "where": x.get("where", ""), "says": x.get("says", "")}
                                                        for x in c.get("claims") or [] if isinstance(x, dict)]})
    return out


def model_view(model_id, lang):
    entry, data, problems = library.find_model(model_id)
    caps = []
    for c in data.get("capability") or []:
        kind = c.get("kind", "")
        key = "board.cap." + kind
        label = i18n.t(key, lang) if key in i18n.catalog("en") else kind
        caps.append({"id": c.get("id"), "kind": kind, "label": label, "spec": c.get("spec", {})})
    srcs = [{"field": k, "doc": v.get("doc", ""), "where": v.get("where", ""), "confidence": v.get("confidence", "unknown"), "note": v.get("note", "")}
            for k, v in (data.get("sources") or {}).items() if isinstance(v, dict)]
    return {"id": entry["id"], "name": entry["name"], "chip": data.get("chip", ""), "origin": entry["origin"], "path": entry["path"],
            "status": entry["status"], "revision": data.get("revision", ""), "homepage": data.get("homepage", ""),
            "flash_mb": data.get("flash_mb"), "psram_mb": data.get("psram_mb"), "source": data.get("source", ""),
            "valid": not problems, "problems": boardtext.explain_all(problems, lang), "screen": entry["screen"], "capabilities": caps,
            "pins": _flatten_pins(data.get("pins")), "i2c_scan": data.get("i2c_scan", []), "sources": srcs,
            "todo": list(data.get("todo") or []), "editable": entry["origin"] == sources.MINE,
            "revision_uncertain": entry["revision_uncertain"], "conflicts": _conflicts(data)}


def mount(wb, get, post, jobs=None):
    """Routes. get / post are server.build's decorators (they turn WorkbenchError into an HTTP error). `jobs` (tests) or `wb.board_jobs` is the BoardJobs to use."""
    jobs = jobs or getattr(wb, "board_jobs", None) or BoardJobs()
    one = asyncio.Lock()

    async def read(fn, *args):
        """Whatever reads a model file that somebody sent: the longest one that is taken costs about a second of the processor, so not in the loop that serves everybody; and one at a time, so an
        import that looks whether the id is free is the one that takes it."""
        async with one:
            return await asyncio.to_thread(fn, *args)

    def refuse(e, lang, status):
        d = boardtext.error_dict(e, lang)
        return json_response({"ok": False, "error": d["message"], "code": d["code"], "problems": d["problems"]}, status)

    @get("/api/models")
    async def models(req):
        rows = library.list_models()
        return json_response(offers.told({"models": [offers.told(r, "path") for r in rows], "boards_dir": str(plugins.boards_dir()),
                                          "ai_generate": {"available": jobs.available()}, "import_link": {"available": True}}, "boards_dir"))

    @get(r"/api/models/([^/]+)")
    async def model(req, model_id):
        lang = lang_of(req)
        try:
            return json_response({"model": offers.told(model_view(model_id, lang), "path")})
        except boardlib.LibraryError as e:
            raise HttpError(404, boardtext.error_dict(e, lang)["message"]) from None

    def text_of(a, lang):
        text = a.get("text")
        if not isinstance(text, str) or not text.strip():
            raise boardlib.LibraryError("no_text")
        return text

    @post("/api/models/validate")
    async def validate(req):
        lang, a = lang_of(req), req.json()
        try:
            data, problems = await read(boardlib.check_text, text_of(a, lang))
        except boardlib.LibraryError as e:
            return refuse(e, lang, 400)
        d = data or {}
        return json_response({"ok": not problems, "id": d.get("id"), "status": bp.effective_status(d, sources.MINE) if d else None,
                              "todo_count": len(d.get("todo") or []), "problems": boardtext.explain_all(problems, lang)})

    @post("/api/models/import")
    async def import_(req):
        lang, a = lang_of(req), req.json()
        try:
            r = await read(library.import_text, text_of(a, lang), a.get("id") or None, bool(a.get("force")))
        except boardlib.LibraryError as e:
            return refuse(e, lang, 409 if e.code in ("exists", "id_taken") else 400)
        return json_response(offers.told({"ok": True, **r, "message": i18n.t("board.import.ok", lang, id=r["id"])}, "path"))

    # ------------------------------------------------------------ import from a link, AI generation

    @post("/api/models/import-link")
    async def import_link(req):
        lang, a = lang_of(req), req.json()
        url = a.get("url")
        try:
            text = await asyncio.to_thread(modelfetch.fetch_text, url.strip() if isinstance(url, str) else "")
            r = await read(library.import_text, text, a.get("id") or None, bool(a.get("force")))
        except boardlib.LibraryError as e:
            return refuse(e, lang, 409 if e.code in ("exists", "id_taken") else 400)
        return json_response(offers.told({"ok": True, **r, "message": i18n.t("board.import.ok", lang, id=r["id"])}, "path"))

    def gen_refuse(e, lang, status=400):
        params = dict(e.params)
        return json_response({"ok": False, "code": e.code, "error": i18n.t("board.gen.err." + e.code, lang, **params)}, 409 if e.code == "busy" else status)

    def files_of(a):
        out = []
        for f in a.get("files") or []:
            if not isinstance(f, dict) or not isinstance(f.get("name"), str):
                raise research.ResearchError("bad_request")
            try:
                out.append((f["name"], base64.b64decode(f.get("data") or "", validate=True)))
            except (binascii.Error, ValueError):
                raise research.ResearchError("bad_request") from None
        return out

    @post("/api/models/generate")
    async def generate(req):
        lang, a = lang_of(req), req.json()
        urls = a.get("urls") if isinstance(a.get("urls"), list) else [x for x in str(a.get("urls") or "").split() if x]
        try:
            jid = jobs.start(str(a.get("name") or ""), [str(u) for u in urls], files_of(a), want_id=a.get("id") or None)
        except research.ResearchError as e:
            return gen_refuse(e, lang)
        return json_response({"ok": True, "job": jid})

    @get(r"/api/models/generate/([0-9a-f]+)")
    async def generate_view(req, jid):
        lang = lang_of(req)
        try:
            return json_response(jobs.view(jid, lang, req.number("since")))
        except research.ResearchError as e:
            return gen_refuse(e, lang, 404)

    @post(r"/api/models/generate/([0-9a-f]+)/stop")
    async def generate_stop(req, jid):
        try:
            jobs.stop(jid)
        except research.ResearchError as e:
            return gen_refuse(e, lang_of(req), 404)
        return json_response({"ok": True})
