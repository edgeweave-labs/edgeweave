#!/usr/bin/env python3
"""check-clean: fail when the platform repository holds anything that belongs to one person's own setup.

This tool carries generic rules only. Words that must never appear (a maintainer's own names, host names, product
names that are not open source) are NOT written here: they live in deny lists outside the repository, named by the
setting `clean_deny` of ~/.config/edgeweave/edgeweave.toml or by the environment variable EDGEWEAVE_CLEAN_DENY
(several files separated by os.pathsep). See docs/reference/configuration.md.

What it checks
  1. Every text file in the working tree (tracked and untracked-not-ignored; submodule contents under deps/ are
     not part of this repository and are not scanned) for private network addresses (RFC 1918 and the shared carrier-grade-NAT range),
     common secret formats, what identifies the devices and pages of one person (the hardware address of a device, whole or cut short; a
     smart-home entity named after a serial number; a link to a private page), and every rule of the deny lists. One private IPv4 address that a third-party protocol
     hard-codes may be registered (`[[allowed_address]]` in tools/check_clean.toml: the exact address, the files,
     and a reason); that silences only the "private network address" rule for that address in those files.
     File names are checked too.
  2. examples/ holds example apps only: an app there without `example = true` in its app.toml is an error.
  3. The root of the repository holds only the documents of ROOT_DOCS: any other `.md` file there is an error. Plans,
     phase notes and status reports belong elsewhere (an issue, a pull request, a notes repository); the
     documentation is under docs/.
  4. The author and committer of the newest commit, and of every commit that is not yet on `main` (the new work of
     a branch), must use a no-reply address or one listed in `allowed_emails` of tools/check_clean.toml.
     Their messages and names are checked against the deny lists, the messages against the rules of 1 too.
     `--history all` checks every commit of the repository instead (for a repository whose history has been cleaned).
     Only with `--require-maintainer` (the maintainer's check before a push) must the committer also be this
     repository's maintainer identity: a personal account as committer links it to the public history on the
     hosting page, and a no-reply address alone does not stop that. Commits made by outsiders, by the hosting
     page's merge button (committer GitHub) or on a fork never trip this rule unless it was asked for.
  5. No part of a login (accounts, passwords, an outside login, their pages and words) is in the tree: the workbench of this repository
     has none. Whoever needs one embeds the workbench with a program of their own (`front`, workbench/httpd.py). check_publish.py also
     looks for it, and for what the rules of 1 find (private network addresses apart), in the lines that unpublished commits add: what was added and removed again is published as history.
  6. Every submodule url of .gitmodules must be on the list `public_submodule_urls` of tools/check_clean.toml
     (the repositories this project publishes): this repository never points at a private one.

When no deny list was loaded the tool says so ("only generic rules ran") and still exits 0, so that a CI run
without the maintainer's lists passes; `--require-private` turns that into a failure (use it on a maintainer's machine).

Content has no allow-list and no inline marker that silences a finding: if a rule matches, rewrite the text
in a general way. The only exception is a registered third-party protocol fixed address (the exact address, the
files, and the reason). An entry that is malformed is an error; an entry that matches nothing is a problem.
Deny-list words and secret formats cannot be registered.
"""
import argparse
import fnmatch
import ipaddress
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POLICY_FILE = Path(__file__).resolve().with_name("check_clean.toml")
DENY_ENV = "EDGEWEAVE_CLEAN_DENY"
CONFIG_ENV = "EDGEWEAVE_CONFIG"
DEFAULT_CONFIG = "~/.config/edgeweave/edgeweave.toml"
MAX_BYTES = 8 * 1024 * 1024
SKIP_PREFIXES = ("deps/", "build/", "out/")
# The only identity that may commit to this repository: the maintainer. A personal no-reply address passes
# `email_ok`, so when the maintainer is required both halves are compared exactly: the name and the address.
# A contributor's own commits arrive with their own author name and address (listed in `allowed_emails` when
# it is personal) and are committed by the maintainer.
EXPECTED_COMMITTER_NAME = "EdgeWeave Labs"
EXPECTED_COMMITTER_EMAIL = "319481507+edgeweave-labs@users.noreply.github.com"
# The only Markdown files the root of the repository may hold.
ROOT_DOCS = {"README.md", "README.zh-TW.md", "CONTRIBUTING.md", "SECURITY.md", "AGENTS.md", "CLAUDE.md"}
# Temporary exception: the spec of a feature that is still being built on its own branches. Remove it (and move the file) when that work is merged.
ROOT_DOCS_TEMPORARY = {"SPEC-METALIO.md"}

# Private IPv4 ranges: RFC 1918 and the shared carrier-grade-NAT range (also used by overlay VPNs). Written as octets and prefix lengths,
# so that this file does not trip over its own rule.
PRIVATE_NETS = [ipaddress.ip_network((ipaddress.IPv4Address(bytes(octets)), bits))
                for octets, bits in (((10, 0, 0, 0), 8), ((172, 16, 0, 0), 12), ((192, 168, 0, 0), 16), ((100, 64, 0, 0), 10))]
IP_RE = re.compile(r"(?<![0-9.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![0-9])")
IP_ADVICE = "use an RFC 5737 documentation address (192.0.2.x, 198.51.100.x, 203.0.113.x)"

# (name, compiled regex, what to do instead): formats of credentials that must never be committed
SECRET_RULES = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"), "never commit a private key"),
    ("access token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|github_pat_[A-Za-z0-9_]{20,}"), "never commit a token"),
    ("api key", re.compile(r"\b(?:sk-ant-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{32,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|xox[baprs]-[A-Za-z0-9-]{10,})"),
     "never commit an API key"),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{24,}"), "never commit a bearer token"),
]

# What identifies the devices and pages of one person. A value invented for a test says so by its form, and only those forms pass: a value that merely looks real cannot be told from a real one.
# A hardware address: 4 to 8 groups of two hexadecimal digits (the last one may be cut short), so that a copied address with its end missing is found as well. Longer runs are fingerprints and dumps.
DEVICE_RE = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{2}([:_-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2})+(?:\1[0-9A-Fa-f]{1,4})?(?![0-9A-Za-z])")
MADE_UP_STARTS = ("aabbcc", "bbccdd", "001122", "112233", "123456", "deadbeef", "ffffff", "000000", "02005e00")
DEVICE_ADVICE = "invent one that shows it: AA:BB:CC:DD:EE:01, 02:00:5e:00:00:01, or the maker's prefix and 00:00:01"
ENTITY_DOMAINS = ("alarm_control_panel|automation|binary_sensor|button|calendar|camera|climate|cover|device_tracker|event|fan|humidifier|image|input_[a-z]+|lawn_mower|light|lock|media_player|"
                  "number|person|remote|scene|script|select|sensor|siren|switch|text|todo|update|vacuum|valve|water_heater|weather")
PERSONAL_RULES = [
    ("smart-home entity of a real device", re.compile(r"(?i)(?<![a-z0-9_.])(?:%s)\.[a-z0-9_]*(?:\d{6}|0x[0-9a-f]{8}|(?<![a-z0-9])[0-9a-f]{12}(?![a-z0-9]))" % ENTITY_DOMAINS),
     "invent a plain name (light.desk); what is in one home belongs in a settings file outside the repository"),
    ("link to a private page", re.compile(r"(?i)\bclaude\.ai/(?:public/)?(?:artifacts?|share|chat|project)/[\w-]{6}|\bchatgpt\.com/(?:share|c|g)/[\w-]{6}|\bgemini\.google\.com/(?:share|app)/\w{6}|"
                                          r"\b(?:docs|drive)\.google\.com/[a-z/]*(?:d|folders)/[\w-]{10}|\bfigma\.com/(?:file|design|proto|board)/\w{6}|\bnotion\.(?:so|site)/\S*[0-9a-f]{32}"),
     "write down what the page says; readers cannot open it"),
]

# The parts of a login (check 5): (what it is, compiled regex), matched against a line. Written so that this file does not trip over its own rules.
ACCOUNT_ADVICE = "the workbench of this repository has no accounts; a login belongs to the program that embeds it (`front`, workbench/httpd.py)"
ACCOUNT_RULES = [
    ("a cookie is set or read", re.compile(r"""(?i)["']set-cook[i]e["']\s*[\]:]|set-cook[i]e:\s|simplecook[i]e|document\.cook[i]e""")),
    ("password hashing", re.compile(r"(?i)arg[o]n2|bcr[y]pt|scr[y]pt|pbkd[f]2")),
    ("an outside login", re.compile(r"(?i)oa[u]th(?!or)|open[i]d|\bo[i]dc\b|\bid_tok[e]n\b|client_secr[e]t|acc[o]unts\.google\.")),
    ("a login address", re.compile(r"""(?i)["'`]/(?:[a-z0-9_-]+/)*(?:log-?[i]n|log-?[o]ut|sign-?[i]n|sign-?[u]p)\b""")),
    ("a password field", re.compile(r"""(?i)\btype\s*[=:]\s*["']passw[o]rd["'](?!.*autocomplete\s*[=:]\s*["']off)|current-passw[o]rd""")),
    ("the words of a login", re.compile(r""":\s*["'](?:Log|Sign)[ -]?(?:[i]n|[o]ut|[u]p)\b|(?i:forg[o]t(?:ten)? (?:your |the )?password)|:\s*["']登[入]|登[出]|帳號登[入]|忘記密[碼]""")),
]
ACCOUNT_FILE_RE = re.compile(r"(?i)(?:^|/)(?:log[i]n|log[o]ut|sign[iu][np]|oa[u]th2?|o[i]dc|acc[o]unts?)(?:[._/-]|$)")


class DenyError(Exception):
    """A deny list that is configured but cannot be used."""


# ---------------------------------------------------------------------------------------------- deny lists
def configured_deny_files(config_path=None):
    """The deny list files named by the environment or the settings file: (paths, where they came from).
    Same precedence as every setting: environment variable > edgeweave.toml. A missing file is an error, not a skip."""
    env = os.environ.get(DENY_ENV)
    if env:
        return [Path(p).expanduser() for p in env.split(os.pathsep) if p.strip()], "environment variable " + DENY_ENV
    cfg = Path(config_path or os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG).expanduser()
    if not cfg.is_file():
        return [], ""
    try:
        val = tomllib.loads(cfg.read_text(encoding="utf-8")).get("clean_deny")
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise DenyError("cannot read %s: %s" % (cfg, e)) from None
    if val is None:
        return [], ""
    if isinstance(val, str):
        val = [val]
    if not isinstance(val, list) or not all(isinstance(v, str) and v.strip() for v in val):
        raise DenyError("%s: `clean_deny` must be a list of file paths" % cfg)
    return [Path(v).expanduser() for v in val], "edgeweave.toml"


def load_deny_file(path):
    """Rules of one deny list: [(name, regex, hint)]. Format: `[[deny]]` tables with `name`, `pattern` (a regular expression) and
    `hint` (what to write instead); the pattern ignores case unless the table has `case_sensitive = true`."""
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise DenyError("deny list %s cannot be read: %s" % (path, e)) from None
    except tomllib.TOMLDecodeError as e:
        raise DenyError("deny list %s is not valid TOML: %s" % (path, e)) from None
    rules = []
    for i, item in enumerate(data.get("deny", []), 1):
        where = "%s: rule #%d" % (path, i)
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("pattern"), str) or not item["pattern"]:
            raise DenyError("%s needs a `name` and a `pattern`" % where)
        try:
            rx = re.compile(item["pattern"], 0 if item.get("case_sensitive") is True else re.I)
        except re.error as e:
            raise DenyError("%s: pattern does not compile: %s" % (where, e)) from None
        rules.append((item["name"], rx, str(item.get("hint") or "rewrite the text in a general way")))
    return rules


def load_deny(paths):
    """(rules, number of lists) of every file in `paths`."""
    rules = []
    for p in paths:
        rules += load_deny_file(p)
    return rules, len(paths)


# ---------------------------------------------------------------------------------------------- policy
def _norm_glob(pattern):
    """A path glob relative to the repository root, with a leading ./ or / removed."""
    p = pattern.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def _wildcard_only(pattern):
    """True when the glob is only * and / (*, **, **/*): it names no file and would cover the tree."""
    core = _norm_glob(pattern).strip("/")
    return bool(core) and set(core) <= {"*", "/"}


def _compile_glob(pattern):
    """Anchor a glob at the repository root. * and ? stay inside one path segment; ** crosses segments."""
    p = _norm_glob(pattern)
    parts = []
    i = 0
    while i < len(p):
        if p[i] == "*":
            if i + 1 < len(p) and p[i + 1] == "*":
                i += 2
                while i < len(p) and p[i] == "*":
                    i += 1
                if i < len(p) and p[i] == "/":
                    i += 1
                    parts.append("(?:[^/]+/)*")
                else:
                    parts.append(".*")
            else:
                parts.append("[^/]*")
                i += 1
        elif p[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(p[i]))
            i += 1
    return re.compile("^" + "".join(parts) + "$")


def _one_private_ipv4(value, where):
    """The exact address of one registration: a single IPv4 inside PRIVATE_NETS, never a network."""
    if not isinstance(value, str) or not value.strip():
        raise DenyError("%s needs one IPv4 address" % where)
    text = value.strip()
    if "/" in text:
        raise DenyError("%s: %s is a network, not one address" % (where, text))
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        raise DenyError("%s: %s is not one IPv4 address" % (where, text)) from None
    if not isinstance(ip, ipaddress.IPv4Address):
        raise DenyError("%s: %s is not one IPv4 address" % (where, text))
    if not any(ip in net for net in PRIVATE_NETS):
        raise DenyError("%s: %s is not a private network address" % (where, ip))
    return str(ip)


def _address_paths(value, where):
    if not isinstance(value, list) or not value:
        raise DenyError("%s needs a non-empty `paths` list" % where)
    out = []
    for p in value:
        if not isinstance(p, str) or not p.strip():
            raise DenyError("%s: each path must be a file glob" % where)
        if _wildcard_only(p):
            raise DenyError("%s: path %s covers every file" % (where, p.strip()))
        out.append(p.strip())
    return out


def _parse_allowed_address(data, path):
    """[[allowed_address]] tables: address, paths, reason. Missing key means none are registered."""
    items = data.get("allowed_address", [])
    if not isinstance(items, list):
        raise DenyError("%s: `allowed_address` must be a list of tables" % path)
    out = []
    for i, item in enumerate(items, 1):
        where = "%s: `allowed_address` entry #%d" % (path, i)
        if not isinstance(item, dict):
            raise DenyError("%s must be a table with address, paths and reason" % where)
        address = _one_private_ipv4(item.get("address"), where)
        paths = _address_paths(item.get("paths"), where)
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise DenyError("%s needs a reason" % where)
        out.append({"address": address, "paths": paths, "reason": reason.strip()})
    return out


def load_policy(path=None):
    """The public settings of this repository (tools/check_clean.toml): allowed_emails, public_submodule_urls, allowed_address."""
    path = Path(path or POLICY_FILE)
    if not path.is_file():
        return {"allowed_emails": [], "public_submodule_urls": [], "allowed_address": []}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise DenyError("cannot read %s: %s" % (path, e)) from None
    out = {}
    for key in ("allowed_emails", "public_submodule_urls"):
        v = data.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise DenyError("%s: `%s` must be a list of strings" % (path, key))
        out[key] = v
    out["allowed_address"] = _parse_allowed_address(data, path)
    return out


def email_ok(email, allowed=()):
    """A no-reply address, or one of the allowed ones (exact address or a glob such as `*@example.org`)."""
    email = email.strip().lower()
    local, _, domain = email.rpartition("@")
    if local in ("noreply", "no-reply") or domain.startswith("users.noreply."):
        return True
    return any(fnmatch.fnmatchcase(email, a.strip().lower()) for a in allowed)


def normalize_url(url):
    """github.com/owner/name for every spelling of a git url (https, ssh, scp-like); a local path stays as it is."""
    u = url.strip()
    m = re.match(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)[:/](.+?)(?:\.git)?/?$", u, re.I)
    if not m or u.startswith(("/", ".", "~", "file:")):
        return u
    return ("%s/%s" % (m.group(1), m.group(2))).lower()


# ---------------------------------------------------------------------------------------------- scanning
def _git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def tracked_files(root):
    r = _git("ls-files", "-co", "--exclude-standard", "-z", cwd=root)
    if r.returncode != 0:
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)
    return sorted(x for x in r.stdout.split("\0") if x)


def _norm_rel(rel):
    p = str(rel).replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def device_address(line):
    """Whether the line holds the hardware address of a device, whole or cut short, that does not show that it is made up."""
    for m in DEVICE_RE.finditer(line):
        groups = m.group(0).lower().split(m.group(1))
        plain = m.group(1) != ":" and len(groups) != 6 and "".join(groups).isdigit()             # 10-20-30-40: numbers, not an address
        if 4 <= len(groups) <= 8 and not plain and not "".join(groups).startswith(MADE_UP_STARTS) and set(groups[3:5]) != {"00"}:
            return True
    return False


def scan_line(line, deny=()):
    """[(rule name, advice)] of the rules that look at one line and have no exceptions: the deny lists, secret formats, what identifies one person's devices and pages."""
    out = [(name, advice) for name, rx, advice in (*deny, *SECRET_RULES) if rx.search(line)]
    if device_address(line):
        out.append(("hardware address of a device", DEVICE_ADVICE))
    return out + [(name, advice) for name, rx, advice in PERSONAL_RULES if rx.search(line)]


def scan_text(rel, text, deny=(), allowed_ips=(), seen=None):
    """Findings for one file's text: [(line number, rule name, advice, the line)].

    `allowed_ips` silences only the private-network rule, and only for those exact addresses.
    Each silenced address is added to `seen` (a set). Nothing else is ever silenced.
    """
    allowed = set()
    for a in allowed_ips:
        allowed.add(a if isinstance(a, ipaddress.IPv4Address) else ipaddress.ip_address(a))
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        out += [(n, name, advice, line.strip()[:160]) for name, advice in scan_line(line, deny)]
        for m in IP_RE.finditer(line):
            try:
                ip = ipaddress.ip_address(m.group(0))
            except ValueError:
                continue
            if any(ip in net for net in PRIVATE_NETS):
                if ip in allowed:
                    if seen is not None:
                        seen.add(ip)
                    continue
                out.append((n, "private network address", IP_ADVICE, line.strip()[:160]))
    return out


def scan_accounts(rel, text):
    """Parts of a login in one file's text: [(line number, rule name, advice, the line)], at most one per line."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        what = next((name for name, rx in ACCOUNT_RULES if rx.search(line)), None)
        if what:
            out.append((n, "accounts and logins (%s)" % what, ACCOUNT_ADVICE, line.strip()[:160]))
    return out


def scan_tree(root, deny=(), allowed_address=()):
    """Findings in the tree. `allowed_address` is the list from load_policy.

    An entry that never silences a real private-network hit is itself a problem: a registration that
    matches nothing has to be removed, so the exception cannot outlive the constant it names.
    """
    entries = []
    for e in allowed_address or ():
        entries.append({"address": e["address"], "ip": ipaddress.ip_address(e["address"]), "paths": e["paths"],
                        "globs": [_compile_glob(p) for p in e["paths"]], "used": False})
    findings = []
    for rel in tracked_files(root):
        if rel.startswith(SKIP_PREFIXES):
            continue
        p = root / rel
        for name, rx, advice in deny:            # file names count too
            if rx.search(rel):
                findings.append("%s: %s in the file name   [%s]" % (rel, name, advice))
        if ACCOUNT_FILE_RE.search(rel):
            findings.append("%s: accounts and logins in the file name   [%s]" % (rel, ACCOUNT_ADVICE))
        try:
            if not p.is_file() or p.is_symlink() or p.stat().st_size > MAX_BYTES:
                continue
            raw = p.read_bytes()
        except OSError:
            continue
        if b"\0" in raw[:8192]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        norm = _norm_rel(rel)
        applicable = [e for e in entries if any(g.search(norm) for g in e["globs"])]
        seen = set()
        for n, name, advice, line in scan_text(rel, text, deny, [e["ip"] for e in applicable], seen) + scan_accounts(rel, text):
            findings.append("%s:%d: %s: %s   [%s]" % (rel, n, name, line, advice))
        for e in applicable:
            if e["ip"] in seen:
                e["used"] = True
    for e in entries:
        if not e["used"]:
            findings.append("allowed_address %s matches nothing (%s)" % (e["address"], ", ".join(e["paths"])))
    return findings


def check_examples(root):
    """Every folder directly under examples/ is one app (examples/<app>/) and must carry `example = true`."""
    out = []
    base = root / "examples"
    if not base.is_dir():
        return out
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        t = d / "app.toml"
        if not t.is_file():
            out.append("examples/%s: no app.toml (examples/ holds example apps only)" % d.name)
            continue
        try:
            meta = tomllib.loads(t.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as e:
            out.append("examples/%s/app.toml: unreadable (%s)" % (d.name, e))
            continue
        if meta.get("example") is not True:
            out.append("examples/%s: app.toml has no `example = true`; user apps belong in the workspace, not in examples/" % d.name)
    return out


def check_root_docs(root):
    """The root holds only the documents of ROOT_DOCS (and the temporary exceptions)."""
    out = []
    for rel in tracked_files(root):
        if "/" in rel or not rel.lower().endswith(".md"):
            continue
        if rel not in ROOT_DOCS and rel not in ROOT_DOCS_TEMPORARY:
            out.append("%s: a Markdown file in the root of the repository (allowed: %s); documentation goes under docs/, plans and notes elsewhere"
                       % (rel, ", ".join(sorted(ROOT_DOCS))))
    return out


def check_submodules(root, policy):
    """Every url of .gitmodules is on the list of repositories this project publishes."""
    gm = root / ".gitmodules"
    if not gm.is_file():
        return []
    allowed = {normalize_url(u) for u in policy["public_submodule_urls"]}
    out = []
    for n, line in enumerate(gm.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        m = re.match(r"^\s*url\s*=\s*(\S.*?)\s*$", line)
        if m and normalize_url(m.group(1)) not in allowed:
            out.append(".gitmodules:%d: submodule url %s is not a public repository of this project (public_submodule_urls in tools/check_clean.toml)"
                       % (n, m.group(1)))
    return out


def check_commits(root, history="new", deny=(), allowed_emails=(), rev_list=None, require_maintainer=False):
    """Author and committer of the commits in scope: a no-reply or allowed address, no deny-list word in names,
    emails or messages, and nothing in a message that a file may not hold.

    Only with `require_maintainer` must the committer be exactly EXPECTED_COMMITTER_NAME with exactly
    EXPECTED_COMMITTER_EMAIL: the maintainer asks for it before a push; everywhere else (outsiders, the
    hosting page's merge button, forks) a committer that is not the maintainer is not a problem.

    `rev_list` (git log arguments such as ["REV", "--not", "--remotes=origin"]) replaces the history scope: exactly those commits are checked."""
    r = _git("rev-parse", "--verify", "-q", "HEAD", cwd=root)
    if r.returncode != 0:
        return []
    if rev_list is not None:
        rng = list(rev_list)
    elif history == "all":
        rng = ["HEAD"]
    else:
        has_main = _git("rev-parse", "--verify", "-q", "main", cwd=root).returncode == 0
        head_is_main = has_main and _git("rev-parse", "main", cwd=root).stdout == _git("rev-parse", "HEAD", cwd=root).stdout
        rng = ["-1", "HEAD"] if (not has_main or head_is_main) else ["main..HEAD"]
    r = _git("log", "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e", *rng, cwd=root)
    recs = [x.strip("\n") for x in r.stdout.split("\x1e") if x.strip()]
    if rev_list is None and rng != ["HEAD"] and not recs:
        recs = [x.strip("\n") for x in _git("log", "-1", "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e", cwd=root).stdout.split("\x1e") if x.strip()]
    out = []
    for rec in recs:
        sha, an, ae, cn, ce, body = rec.split("\x1f", 5)
        if not email_ok(ae, allowed_emails):
            out.append("commit %s: author <%s> is not a no-reply address; use the repository's no-reply address (or list it in allowed_emails of tools/check_clean.toml)"
                       % (sha[:10], ae))
        if require_maintainer and (cn != EXPECTED_COMMITTER_NAME or ce.strip().lower() != EXPECTED_COMMITTER_EMAIL):
            out.append("commit %s: committer %s <%s> must be %s <%s> (the maintainer identity); a personal account as committer links it to the public history"
                       % (sha[:10], cn, ce, EXPECTED_COMMITTER_NAME, EXPECTED_COMMITTER_EMAIL))
        who = "%s <%s> %s <%s>" % (an, ae, cn, ce)
        found = [(name, "author/committer", advice) for name, rx, advice in deny if rx.search(who)]
        found += dict.fromkeys((name, "message", advice) for _, name, advice, _ in scan_text("", body, deny))
        out += ["commit %s: %s in the %s   [%s]" % (sha[:10], name, label, advice) for name, label, advice in found]
    return out


def check_added_lines(root, rev_list, deny=()):
    """Parts of a login, and what scan_line finds, in the lines that the commits of `rev_list` (arguments of git log) add, whatever became of them later."""
    r = _git("-c", "core.quotepath=off", "log", "-p", "-U0", "--no-color", "--no-ext-diff", "--no-renames", "--format=%x1e%H", *rev_list, "--", ".", ":(exclude)deps", cwd=root)
    if r.returncode != 0:
        return ["the commits to publish cannot be read: %s" % (r.stderr.strip().splitlines() or ["git log failed"])[-1]]
    out, sha, rel, head = [], "", "", False
    for line in r.stdout.split("\n"):
        if line.startswith("\x1e"):
            sha = line[1:11]
        elif line.startswith("diff --git "):
            head = True
        elif line.startswith("@@"):
            head = False
        elif head and line.startswith("+++ b/"):
            rel = line[6:].rstrip("\t")
            if ACCOUNT_FILE_RE.search(rel):
                out.append("commit %s: %s: accounts and logins in the file name   [%s]" % (sha, rel, ACCOUNT_ADVICE))
        elif not head and line.startswith("+"):
            found = [(name, advice) for _, name, advice, _ in scan_accounts(rel, line[1:])] + scan_line(line[1:], deny)
            out += ["commit %s: %s: %s: %s   [%s]" % (sha, rel, name, line[1:].strip()[:160], advice) for name, advice in found]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--history", choices=("new", "all"), default="new", help="which commits to check (default: HEAD and commits not on main)")
    ap.add_argument("--no-history", action="store_true", help="skip the commit check (for a tree that is not a git checkout)")
    ap.add_argument("--deny", action="append", default=[], metavar="FILE", help="one more deny list (besides clean_deny / EDGEWEAVE_CLEAN_DENY)")
    ap.add_argument("--require-private", action="store_true", help="fail when no deny list was loaded (use on a maintainer's machine)")
    ap.add_argument("--require-maintainer", action="store_true", help="the committer must be the maintainer identity (the maintainer's check before a push)")
    ap.add_argument("--policy", default=str(POLICY_FILE), help="public settings of this repository (default: tools/check_clean.toml)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    try:
        files, _ = configured_deny_files()
        files = files + [Path(p).expanduser() for p in a.deny]
        deny, nlists = load_deny(files)
        policy = load_policy(a.policy)
    except DenyError as e:
        print("check-clean: %s" % e, file=sys.stderr)
        return 1
    problems = scan_tree(root, deny, policy["allowed_address"]) + check_examples(root) + check_root_docs(root) + check_submodules(root, policy)
    if not a.no_history:
        problems += check_commits(root, a.history, deny, policy["allowed_emails"], require_maintainer=a.require_maintainer)
    for p in problems:
        print(p)
    if nlists == 0:
        print("check-clean: WARNING: only generic rules ran (no private deny list loaded; set `clean_deny` or %s)" % DENY_ENV, file=sys.stderr)
        if a.require_private:
            print("check-clean: --require-private: no deny list, failing", file=sys.stderr)
            return 1
    if problems:
        print("\ncheck-clean: %d problem(s)" % len(problems), file=sys.stderr)
        return 1
    print("check-clean: ok" + ("" if nlists == 0 else " (checked with %d private rules from %d lists)" % (len(deny), nlists)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
