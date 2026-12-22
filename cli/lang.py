"""Text of the command line: one catalog (i18n/<lang>/cli.json), language from EDGEWEAVE_LANG / LC_ALL / LANG, English by default.
The language is read every time a text is asked for, so a test or a script can switch it with the environment."""
from i18n import cli_lang, t


def T(key, /, **params):
    return t(key, cli_lang(), **params)
