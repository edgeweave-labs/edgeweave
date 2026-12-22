"""The words the Hub says to people: messages, reasons and headlines in its replies.

English is the source language. A caller that wants another language says so with the optional `lang` argument of the
`hub.deploy` methods (the CLI sends its own language, the workbench the browser's); without it the reply is English.
The language is kept in a context variable for the length of one RPC, so the code that writes a sentence does not need
to carry it around:

    from hub import msg
    msg.use("zh-TW")                     # at the start of the RPC
    msg.M("check.ok", app="clock")       # catalog key "hub.check.ok", text in the current language

Text that is written to the state file (for example why an app was stopped) is stored as a message code with its
parameters (`dump`), and put into words (`load`) when someone asks, so it follows the asker's language. An exception that may end up there is a `Said`: it carries such a message instead of words.

The command line (cli/main.py) chooses the language of its process at its start, for the sentences of errors raised in it.
"""
import contextlib
import contextvars
import logging
import secrets

import i18n

PREFIX = "hub."
log = logging.getLogger("edgeweave.hub")
# Why a call got no answer, as the Hub writes it into the reply. It can end up in a stored record (nodehealth's log_error), so cli/health.py recognizes these formats to say them in the reader's language.
NOT_CONNECTED, WENT_AWAY, NO_ANSWER = "沒有這個節點，或它目前離線", "節點在回覆前離線了", "節點在 %.1f 秒內沒有回覆"
TOO_LARGE = "too_large: "                # how the error of a call begins when its request or its answer is more than one message holds (link/session.py)
_lang = contextvars.ContextVar("weave_hub_lang", default=i18n.DEFAULT)


def use(lang):
    """Choose the language for the rest of this task; an unknown or empty value means English."""
    return _lang.set(i18n.normalize(lang) or i18n.DEFAULT)


def reset(token):
    """Back to the language before the `use` that returned `token`."""
    _lang.reset(token)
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


def too_large(size, limit):
    """The error of a call whose request or answer (`size` bytes) is longer than one message (`limit` bytes), or of a device whose declaration is."""
    return TOO_LARGE + "%d kB, the limit is %d kB" % (-(-size // 1024), limit // 1024)


Worded = i18n.Worded


class Failure(Worded, RuntimeError):
    """A failure whose text is for whoever asked: a device refused, did not answer or said why not."""


def noted(e):
    """Write an exception that no rule expected into the log of the program (call this while it is being handled). Returns the number under which it is there. Its text may hold a path, a value
    of somebody else or a piece of a file, and whoever asked cannot do anything with it: they get the number."""
    no = secrets.token_hex(4)
    log.error("internal error %s", no, exc_info=e)
    return no


def internal(e):
    """What a program answers when a call ended in an exception: the words of one that was written for people, the number of any other."""
    if isinstance(e, Worded):
        return "internal: %s" % e
    return "internal: something went wrong in the program (%s), its log has the reason under this number" % noted(e)


def T(code, /, **params):
    """The same message, not yet in words (for text that is stored or built before the language is known). Of a `Said` parameter the message is kept, not the words."""
    return i18n.Tr(PREFIX + code, **{k: v.args[0] if isinstance(v, Said) else v for k, v in params.items()})


class Said(Worded):
    """An exception raised with a T() message; str() gives its text in the current language."""

    def __str__(self):
        return say(self.args[0])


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
