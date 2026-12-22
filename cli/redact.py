"""Take secrets out of text before it is written into a file people pass on (weave device diagnose).

Two nets: the secrets this installation knows (their exact values, wherever they appear) and whatever looks like one (`password=…`, `"token": "…"`, `Bearer …`, user:password in an address).
"""
import json
import re
from pathlib import Path

MARK = "[redacted]"
MIN_LEN = 4                    # a shorter value would take ordinary text apart (and one under 8 characters counts only as a whole word)
NAME = r"(?:pass(?:word|wd|phrase)?|pwd|psk|ssid|secret|token|credential|authorization|cookie|api[_-]?key|private[_-]?key|node[_-]?key|pairing[_-]?key)"
SECRET_NAME = re.compile(NAME, re.I)
ENV_NAME = re.compile(r"PASS|PSK|SSID|SECRET|TOKEN|KEY|CREDENTIAL", re.I)
_VALUE = r"(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\s,;&}\]\"']+)"
PATTERNS = (
    (re.compile(r"\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1 " + MARK),
    (re.compile(r"(\b[\w-]*" + NAME + r"[\w-]*[\"']?\s*[:=]\s*)" + _VALUE, re.I), r"\1" + MARK),
    (re.compile(r"(\w+://)[^\s/@:]+:[^\s/@]+@"), r"\1" + MARK + "@"),
)


def secrets_in(obj):
    """The strings that stand under a secret's name, anywhere in decoded JSON."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and SECRET_NAME.search(str(k)):
                yield v
            else:
                yield from secrets_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from secrets_in(v)


def known(state_dir, secrets_dir):
    """(the secrets of this installation, [what could not be read]): the Hub's token, the pairing keys, secrets in the state file, the values of the secrets files."""
    values, unread = set(), []
    for name in ("hub.json", "pairing.json", "state.json"):
        p = Path(state_dir) / name
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            unread.append("%s: %s" % (p, type(e).__name__))
            continue
        values.update(v for v in d.values() if isinstance(v, str)) if name == "pairing.json" and isinstance(d, dict) else values.update(secrets_in(d))
    from hub.auth import load_env
    for p in sorted(Path(secrets_dir).glob("*.env")):
        try:
            values.update(v for k, v in load_env(p, require_private=False).items() if ENV_NAME.search(k))
        except (OSError, ValueError) as e:
            unread.append("%s: %s" % (p, type(e).__name__))
    return values, unread


class Redactor:
    def __init__(self, values=()):
        self.values = set()
        self.add(values)

    def add(self, values):
        self.values.update(v for v in values if isinstance(v, str) and len(v) >= MIN_LEN)
        alt = "|".join(re.escape(v) if len(v) >= 8 else r"(?<!\w)%s(?!\w)" % re.escape(v) for v in sorted(self.values, key=len, reverse=True))
        self._known = re.compile(alt, re.I) if alt else None

    def text(self, s):
        s = str(s)
        if self._known is not None:
            s = self._known.sub(MARK, s)
        for rx, to in PATTERNS:
            s = rx.sub(to, s)
        return s

    def value(self, obj):
        """The same for decoded JSON: every string, and whatever stands under a secret's name."""
        if isinstance(obj, dict):
            return {self.text(k): MARK if SECRET_NAME.search(str(k)) and isinstance(v, (str, dict, list)) and v else self.value(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.value(v) for v in obj]
        return self.text(obj) if isinstance(obj, str) else obj
