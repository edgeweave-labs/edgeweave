"""The workbench's model library: what /api/models says. Library code is contract/boardlib.py (same rules as `weave board`).

    GET  /api/models            {models: [...], boards_dir, ai_generate: {available}, import_link: {available}}
    GET  /api/models/<id>       {model: {...}}  (fields, screen, capabilities, pins, sources, todo, problems)
    POST /api/models/validate   {text}            -> {ok, id, status, todo_count, problems}
    POST /api/models/import     {name, text, id?, force?}  -> {ok, id, status, ...}; a refusal is HTTP 400/409 with
                                {ok: false, error, code, problems: [{path, code, reason}]}

Language of every sentence: req.lang (set by the server from ?lang= / X-Weave-Lang / Accept-Language), else those headers here.
Nothing here starts an AI or fetches a link: both entries are reported as not available yet.
"""
import i18n
import plugins
from contract import boardlib, boardprofile as bp
from plugins import sources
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


def model_view(model_id, lang):
    entry, data, problems = boardlib.find_model(model_id)
    caps = []
    for c in data.get("capability") or []:
        kind = c.get("kind", "")
        key = "board.cap." + kind
        label = i18n.t(key, lang) if key in i18n.catalog("en") else kind
        caps.append({"id": c.get("id"), "kind": kind, "label": label, "spec": c.get("spec", {})})
    srcs = [{"field": k, "doc": v.get("doc", ""), "where": v.get("where", ""), "confidence": v.get("confidence", "unknown")}
            for k, v in (data.get("sources") or {}).items() if isinstance(v, dict)]
    return {"id": entry["id"], "name": entry["name"], "chip": data.get("chip", ""), "origin": entry["origin"], "path": entry["path"],
            "status": entry["status"], "revision": data.get("revision", ""), "homepage": data.get("homepage", ""),
            "flash_mb": data.get("flash_mb"), "psram_mb": data.get("psram_mb"), "source": data.get("source", ""),
            "valid": not problems, "problems": bp.explain_all(problems, lang), "screen": entry["screen"], "capabilities": caps,
            "pins": _flatten_pins(data.get("pins")), "i2c_scan": data.get("i2c_scan", []), "sources": srcs,
            "todo": list(data.get("todo") or []), "editable": entry["origin"] == sources.MINE}


def mount(wb, get, post):
    """Routes. get / post are server.build's decorators (they turn WorkbenchError into an HTTP error)."""

    def refuse(e, lang, status):
        d = e.to_dict(lang)
        return json_response({"ok": False, "error": d["message"], "code": d["code"], "problems": d["problems"]}, status)

    @get("/api/models")
    async def models(req):
        rows = boardlib.list_models()
        return json_response({"models": rows, "boards_dir": str(plugins.boards_dir()),
                              "ai_generate": {"available": False}, "import_link": {"available": False}})

    @get(r"/api/models/([^/]+)")
    async def model(req, model_id):
        lang = lang_of(req)
        try:
            return json_response({"model": model_view(model_id, lang)})
        except boardlib.LibraryError as e:
            raise HttpError(404, e.to_dict(lang)["message"]) from None

    def text_of(a, lang):
        text = a.get("text")
        if not isinstance(text, str) or not text.strip():
            raise boardlib.LibraryError("no_text")
        return text

    @post("/api/models/validate")
    async def validate(req):
        lang, a = lang_of(req), req.json()
        try:
            data, problems = boardlib.check_text(text_of(a, lang))
        except boardlib.LibraryError as e:
            return refuse(e, lang, 400)
        d = data or {}
        return json_response({"ok": not problems, "id": d.get("id"), "status": bp.effective_status(d, sources.MINE) if d else None,
                              "todo_count": len(d.get("todo") or []), "problems": bp.explain_all(problems, lang)})

    @post("/api/models/import")
    async def import_(req):
        lang, a = lang_of(req), req.json()
        try:
            r = boardlib.import_text(text_of(a, lang), a.get("id") or None, bool(a.get("force")))
        except boardlib.LibraryError as e:
            return refuse(e, lang, 409 if e.code in ("exists", "id_taken") else 400)
        return json_response({"ok": True, **r, "message": i18n.t("board.import.ok", lang, id=r["id"])})
