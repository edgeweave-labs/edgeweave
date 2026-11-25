"""The words the Hub says to people: messages, reasons and headlines in its replies.

English is the source language. A caller that wants another language says so with the optional `lang` argument of the
`hub.deploy` methods (the CLI sends its own language, the workbench the browser's); without it the reply is English.
The language is kept in a context variable for the length of one RPC, so the code that writes a sentence does not need
to carry it around:

    from hub import msg
    msg.use("zh-TW")                     # at the start of the RPC
    msg.M("check.ok", app="clock")       # catalog key "hub.check.ok", text in the current language

Text that is written to the state file (for example why an app was stopped) is stored as a message code with its
parameters (`dump`), and put into words (`load`) when someone asks, so it follows the asker's language.
"""
import contextlib
import contextvars

import i18n

PREFIX = "hub."
_lang = contextvars.ContextVar("weave_hub_lang", default=i18n.DEFAULT)


def use(lang):
    """Choose the language for the rest of this task; an unknown or empty value means English."""
    return _lang.set(i18n.normalize(lang) or i18n.DEFAULT)


@contextlib.contextmanager
def using(lang):
    """The language for the code inside the block only (the reasons a planner returns are written when it runs); the previous one comes back afterwards."""
    token = _lang.set(i18n.normalize(lang) or i18n.DEFAULT)
    try:
        yield
    finally:
        _lang.reset(token)


def current():
    return _lang.get()


def M(code, /, **params):
    """The text of catalog key `hub.<key>` in the current language. A list parameter is joined with the language's list separator."""
    return i18n.text(i18n.Tr(PREFIX + code, **params), _lang.get())


def T(code, /, **params):
    """The same message, not yet in words (for text that is stored or built before the language is known)."""
    return i18n.Tr(PREFIX + code, **params)


def say(msg, lang=None):
    """A string, or a message built with T(), in `lang` (default: the current language)."""
    return i18n.text(msg, lang or _lang.get())


def dump(msg):
    """A T() message as plain JSON (for the state file); a plain string stays a string."""
    if isinstance(msg, i18n.Tr):
        return {"key": msg.key, "params": {k: dump(v) for k, v in msg.params.items()}}
    if isinstance(msg, (list, tuple)):
        return [dump(x) for x in msg]
    if msg is None or isinstance(msg, (str, int, float, bool)):
        return msg
    return str(msg)                      # an exception, a path: the words are what is kept


def load(obj):
    """The inverse of dump()."""
    if isinstance(obj, dict) and "key" in obj and "params" in obj:
        return i18n.Tr(obj["key"], **{k: load(v) for k, v in obj["params"].items()})
    if isinstance(obj, list):
        return [load(x) for x in obj]
    return obj
