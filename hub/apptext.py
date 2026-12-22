"""The words an app declares about itself in app.toml: its title (`name`), one character for its tile (`mark`), one sentence (`summary`), and the same in other languages:

    name = "Comfort"
    summary = "Temperature and humidity on every screen."

    [i18n.zh-TW]
    name = "溫濕度"
    summary = "把溫度和濕度顯示在每個螢幕上。"

One reader for everybody who shows an app (the Hub, the app sources, the workbench): `declared` takes what is there and leaves out what is not usable, `problem` says what
is wrong (the app loader refuses the app with it), `in_lang` gives the words for one reader. Nothing is made up for an app that says nothing: its title is its id.
"""
NAME_MAX = 40
TEXT_KEYS = ("name", "mark", "summary")


def _usable(key, v):
    if not isinstance(v, str) or not v.strip():
        return None
    v = " ".join(v.split())
    if key == "mark":
        return v if len(v) == 1 else None
    return v if key != "name" or len(v) <= NAME_MAX else None


def _texts(table):
    return {k: v for k, v in ((k, _usable(k, table.get(k))) for k in TEXT_KEYS) if v is not None}


def declared(raw):
    """{name, mark, summary, i18n} of a parsed app.toml (or of a row that carries the same keys). name and mark are None and summary is "" when the app does not say."""
    langs = raw.get("i18n")
    langs = {lang: _texts(t) for lang, t in langs.items() if isinstance(t, dict)} if isinstance(langs, dict) else {}
    own = _texts(raw)
    return {"name": own.get("name"), "mark": own.get("mark"), "summary": own.get("summary", ""), "i18n": {k: v for k, v in langs.items() if v}}


def problem(raw):
    """What is wrong with the words of an app.toml: the key ("name", "i18n.zh-TW.mark"), or None. An empty text is not wrong, it says nothing."""
    langs = raw.get("i18n", {})
    if not isinstance(langs, dict):
        return "i18n"
    for prefix, t in [("", raw)] + [("i18n.%s." % lang, t) for lang, t in langs.items()]:
        if not isinstance(t, dict):
            return prefix[:-1]
        for k in TEXT_KEYS + (tuple(set(t) - set(TEXT_KEYS)) if prefix else ()):
            v = t.get(k, "")
            if k not in TEXT_KEYS or not isinstance(v, str) or (v.strip() and _usable(k, v) is None):
                return prefix + k
    return None


def filled(row, over):
    """`row` with the words of `over` put over its own, word by word: only what `over` says replaces something."""
    a, b = declared(row), declared(over)
    langs = {lang: {**a["i18n"].get(lang, {}), **b["i18n"].get(lang, {})} for lang in list(a["i18n"]) + [x for x in b["i18n"] if x not in a["i18n"]]}
    return {"name": b["name"] or a["name"], "mark": b["mark"] or a["mark"], "summary": b["summary"] or a["summary"], "i18n": langs}


def in_lang(row, app, lang=None):
    """{title, mark, summary} for a reader of `lang`. A word the language does not have falls back to the app's main one, a missing title to the app's id,
    a missing mark to the first character of the title."""
    d = declared(row)
    t = d["i18n"].get(lang) or {}
    title = t.get("name") or d["name"] or app
    mark = t.get("mark") or (d["mark"] if "name" not in t else None) or title[0].upper()
    return {"title": title, "mark": mark, "summary": t.get("summary") or d["summary"]}


def localised(row, app, lang=None):
    """A row of an app list for one reader: the declared words of all languages are replaced by {title, mark, summary}."""
    out = {k: v for k, v in row.items() if k not in ("name", "i18n")}
    out.update(in_lang(row, app, lang))
    return out
