"""One set of words for every surface: the workbench (browser), the workbench server, and the `weave` command line.

Catalogs are flat JSON files `i18n/<lang>/*.json` (key -> text, `{name}` placeholders); every file of a language is merged.
English is the source language and the fallback: a key that a language does not have shows the English text, and a key
that nobody has shows the key itself (so a missing translation is visible, never a crash). Which words mean what is
fixed in docs/reference/glossary.md; new words go there first.

    from i18n import t, cli_lang
    t("cli.deploy.done", cli_lang(), app="clock")

Language choice:
  browser   navigator.languages in the page (static/i18n.js); the page tells the server with `?lang=` or `X-Weave-Lang`
  server    `?lang=`, then `X-Weave-Lang`, then Accept-Language, then English
  CLI       EDGEWEAVE_LANG, then LC_ALL / LC_MESSAGES / LANG (zh_TW.UTF-8, zh-Hant... -> zh-TW), then English
"""
import sdk_path  # noqa: F401  (the SDK submodule on sys.path, EDGEWEAVE_BUILD)
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT = "en"
LANGS = {"en": "English", "zh-TW": "繁體中文"}
_cache = {}
_extras = []                    # folders of the plugins that bring words (plugins/loader.py), each like this one


def normalize(tag):
    """'zh_TW.UTF-8', 'zh-Hant-TW', 'zh', 'EN-us' -> a supported language code, or None."""
    if not tag:
        return None
    base = re.split(r"[.@:]", str(tag).strip(), maxsplit=1)[0].replace("_", "-").lower()
    if base in ("", "c", "posix"):
        return None
    if base.startswith("zh"):
        return "zh-TW"                 # one Chinese catalog: Traditional; Simplified readers get it too until a zh-CN catalog exists
    if base.startswith("en"):
        return "en"
    return None


def pick(accept):
    """Best supported language from an Accept-Language header or a list of tags (navigator.languages)."""
    items = accept if isinstance(accept, (list, tuple)) else str(accept or "").split(",")
    scored = []
    for i, it in enumerate(items):
        tag, _, q = str(it).partition(";q=")
        try:
            w = float(q) if q else 1.0
        except ValueError:
            w = 0.0
        lang = normalize(tag)
        if lang and w > 0:
            scored.append((-w, i, lang))
    return sorted(scored)[0][2] if scored else DEFAULT


def cli_lang(env=None):
    env = os.environ if env is None else env
    for k in ("EDGEWEAVE_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        lang = normalize(env.get(k))
        if lang:
            return lang
        if env.get(k) not in (None, ""):
            return DEFAULT                 # an explicit non-Chinese, non-English locale: English
    return DEFAULT


def catalog(lang):
    """The merged catalog of one language (a dict); cached."""
    if lang not in LANGS:
        lang = DEFAULT
    if lang not in _cache:
        out = {}
        for p in sorted((HERE / lang).glob("*.json")):
            out.update(json.loads(p.read_text(encoding="utf-8")))
        for folder in _extras:
            for p in sorted((folder / lang).glob("*.json")):
                for key, words in json.loads(p.read_text(encoding="utf-8")).items():
                    out.setdefault(key, words)           # a plugin adds words, it does not change those of the platform
        _cache[lang] = out
    return _cache[lang]


def set_extras(folders):
    if folders != _extras:
        _extras[:] = folders
        _cache.clear()


def reload():
    _cache.clear()


def t(key, lang=None, /, **params):
    text = catalog(lang or DEFAULT).get(key)
    if text is None:
        text = catalog(DEFAULT).get(key, key)
    if params:
        try:
            return text.format(**params)
        except (KeyError, IndexError, ValueError):
            return text
    return text


class Worded(Exception):
    """An error whose text was written for whoever asked: it goes out as it is. Every class that is raised with a sentence of the catalog is one; every other exception is told by a number (hub/msg.py `internal`)."""


class Tr:
    """A message that is not written yet: a catalog key with parameters (which may be Tr, lists of them, or plain values).
    Pure code builds these; the surface that knows the language turns them into text with `text()`."""
    __slots__ = ("key", "params")

    def __init__(self, key, /, **params):
        self.key, self.params = key, params

    def __repr__(self):
        return "Tr(%r, %r)" % (self.key, self.params)

    def __eq__(self, other):
        return isinstance(other, Tr) and (self.key, self.params) == (other.key, other.params)

    def __hash__(self):
        return hash(self.key)


def text(msg, lang=None):
    """A plain string, a Tr, or a list (joined with the language's list separator `sep`) -> text in `lang`."""
    if isinstance(msg, Tr):
        if msg.key == "":                                   # Tr("", parts=[...]): pieces written one after the other
            return "".join(text(x, lang) for x in msg.params["parts"])
        return t(msg.key, lang, **{k: text(v, lang) for k, v in msg.params.items()})
    if isinstance(msg, (list, tuple)):
        return t("sep", lang).join(text(x, lang) for x in msg)
    return "" if msg is None else str(msg)
