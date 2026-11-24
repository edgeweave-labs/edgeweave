"""Installed versions are taken out of git: a version is a git commit of the app's own repository, and what is taken out is the app as it is in that
commit, not the working folder.

One repository per app (the workspace): app.toml is at the repository's root and the path is empty. Example apps live in the platform
repository under examples/<name>/, and their path is examples/<name>.
Only `git rev-parse / log / archive / status` are used; none of them touches the working folder or the index.
The first argument is a plugins.sources.AppLoc (.repo = the repository's path, .path = where the app is in it, .app = the name).
The files taken out go into the state folder (hub/deploystate.py), so whatever happens to the working folder later does not touch what is live.
"""
import io
import os
import re
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

from hub import msg

APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
EXCLUDE_DIRS = {"shots", "design", "fixtures", "tests", ".vibe"}        # screenshots, designs, fixtures, the app's own tests, vibe records: not needed when installed
EXCLUDE_TOP = {".git", ".gitignore"}                                      # the repository itself
MAX_FILE = 4 * 1024 * 1024
GIT_TIMEOUT = 30


class SourceError(Exception):
    pass


def check_app_name(name):
    if not isinstance(name, str) or not APP_NAME_RE.match(name):
        raise SourceError(msg.M("src.bad_name", name=repr(name)))
    return name


def git(repo, *args, timeout=GIT_TIMEOUT, binary=False):
    try:
        r = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError) as e:
        raise SourceError(msg.M("src.git_failed", err=e)) from None
    if r.returncode != 0:
        raise SourceError(msg.M("src.git_command_failed", command=args[0], err=r.stderr.decode("utf-8", "replace").strip()[:300]))
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def _pathspec(loc):
    return loc.path or "."


def _tree_path(loc, rel=""):
    """The path inside the repository: <where the app is>/<rel> (no prefix when the app is the repository)."""
    return "/".join(x for x in (loc.path, rel) if x)


def _check_repo(loc):
    if not Path(loc.dir).is_dir():
        raise SourceError(msg.M("src.no_app", app=loc.app))
    if loc.path == "":                                   # 每個 app 自己一個 repo：資料夾本身要是 repo 的最上層，不然 git 會去用外面的 repo
        top = subprocess.run(["git", "-C", str(loc.repo), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != Path(loc.repo).resolve():
            raise SourceError(msg.M("src.not_a_repo", app=loc.app))


def resolve(loc, version=None):
    """The full commit sha. No version = the latest commit that touched this app (for an example app only commits that touched examples/<name>/ count)."""
    check_app_name(loc.app)
    _check_repo(loc)
    if version in (None, ""):
        try:
            sha = git(loc.repo, "log", "-1", "--format=%H", "--", _pathspec(loc)).strip()
        except SourceError:
            sha = ""                                      # 剛 git init、還沒有 commit 時 git log 會失敗
        if not sha:
            raise SourceError(msg.M("src.no_commit", app=loc.app))
    else:
        if not re.match(r"^[A-Za-z0-9._/@~^-]{1,200}$", str(version)) or str(version).startswith("-"):
            raise SourceError(msg.M("src.bad_version", version=repr(version)))
        try:
            sha = git(loc.repo, "rev-parse", "--verify", "--quiet", str(version) + "^{commit}").strip()
        except SourceError:
            raise SourceError(msg.M("src.no_version", version=version)) from None
    try:
        git(loc.repo, "cat-file", "-e", "%s:%s" % (sha, _tree_path(loc, "app.toml")))
    except SourceError:
        raise SourceError(msg.M("src.no_file", short=sha[:8], path=_tree_path(loc, "app.toml"))) from None
    return sha


def subject(loc, sha):
    try:
        return git(loc.repo, "log", "-1", "--format=%s", sha).strip()
    except SourceError:
        return ""


def commit_time(loc, sha):
    try:
        return int(git(loc.repo, "log", "-1", "--format=%ct", sha).strip())
    except (SourceError, ValueError):
        return None


def log(loc, limit=20):
    """最近動過這個 app 的 commit，新的在前。"""
    check_app_name(loc.app)
    _check_repo(loc)
    out = git(loc.repo, "log", "-%d" % max(1, min(int(limit), 200)), "--format=%H%x1f%ct%x1f%s", "--", _pathspec(loc))
    rows = []
    for line in out.splitlines():
        parts = line.split("\x1f", 2)
        if len(parts) == 3:
            rows.append({"version": parts[0], "short": parts[0][:8], "at": int(parts[1]), "subject": parts[2]})
    return rows


def dirty(loc):
    """工作目錄裡這個 app 有沒有還沒 commit 的改動（有的話它們不會上線）。"""
    check_app_name(loc.app)
    _check_repo(loc)
    return bool(git(loc.repo, "status", "--porcelain", "--", _pathspec(loc)).strip())


def _skipped(rel):
    top = rel.split("/", 1)[0]
    return top in EXCLUDE_DIRS or top in EXCLUDE_TOP


def content_ids(loc, shas):
    """每個 commit 裡「會上線的內容」的指紋：{sha: id}。只算會被取出來的檔案（不含 shots／design／fixtures／tests／.vibe），
    所以只改了縮圖、設計稿或測試的 commit 和上一版算同一個內容；vibe「回到這一版」產生的新 commit 也會和原本那一版算同一個內容。"""
    import hashlib
    check_app_name(loc.app)
    prefix = loc.path + "/" if loc.path else ""
    out = {}
    for sha in dict.fromkeys(shas):
        try:
            raw = git(loc.repo, "ls-tree", "-r", "-z", sha, "--", _pathspec(loc))
        except SourceError:
            continue
        h = hashlib.sha1()
        for ent in sorted(x for x in raw.split("\0") if x):
            meta, _, path = ent.partition("\t")
            rel = path[len(prefix):] if prefix and path.startswith(prefix) else path
            if _skipped(rel):
                continue
            h.update(("%s %s\0" % (rel, meta.split()[2] if len(meta.split()) > 2 else "")).encode("utf-8"))
        out[sha] = h.hexdigest()
    return out


def list_apps(source):
    """一個來源（plugins.sources.AppSource）裡所有小專案（還沒上線的也要讓平台看得到）：id、說明、標籤、最新可上線版本。

    summary／tags 讀工作目錄的 app.toml（純顯示用，上線只認 commit 裡的）。
    version 是最近動過這個 app 的 commit，沒有就是還沒 commit（或還不是 git repo），不能上線。
    讀不出來的不隱藏：id 照目錄名，summary 說明原因。
    """
    out = []
    base = Path(source.dir)
    if not base.is_dir():
        return out
    for d in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")):
        app = d.name
        if not APP_NAME_RE.match(app) or not (d / "app.toml").is_file():
            continue
        summary, tags = "", []
        try:
            meta = tomllib.loads((d / "app.toml").read_text(encoding="utf-8"))
            summary = meta.get("summary", "") if isinstance(meta.get("summary", ""), str) else ""
            tags = meta.get("tags", []) if isinstance(meta.get("tags", []), list) else []
        except (OSError, tomllib.TOMLDecodeError, ValueError):
            summary = msg.M("src.unreadable_toml")
        try:
            rows = log(source.loc_for(d), 1)
            version = rows[0]["short"] if rows else None
        except SourceError:
            version = None
        out.append({"id": app, "summary": summary, "tags": tags, "version": version})
    return out


def extract(loc, sha, dest):
    """把 sha 裡這個 app 的內容取出到 dest（已存在就不動：版本內容不會變）。回傳 dest。
    先取到暫存資料夾再改名，中途失敗不會留下半份。只收一般檔案；路徑跳出 app 資料夾或有符號連結都整份拒絕。"""
    check_app_name(loc.app)
    dest = Path(dest)
    if (dest / "app.toml").exists():
        return dest
    base = loc.path
    prefix = base + "/" if base else ""
    raw = git(loc.repo, "archive", "--format=tar", sha, "--", _pathspec(loc), binary=True, timeout=120)
    tmp = dest.with_name(dest.name + ".tmp-%d" % os.getpid())
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
            for m in tf.getmembers():
                name = m.name
                nm = name.rstrip("/")
                if m.isdir() and (nm in (base, "", ".") or base.startswith(nm + "/")):       # the app's own folder and its parents in the repo
                    continue
                if (prefix and not name.startswith(prefix)) or ".." in Path(name).parts:
                    raise SourceError(msg.M("src.bad_path", name=name))
                rel = Path(name[len(prefix):])
                if m.issym() or m.islnk() or not (m.isreg() or m.isdir()):
                    raise SourceError(msg.M("src.not_regular", name=name))
                if rel.parts and _skipped(rel.as_posix()):
                    continue
                target = tmp / rel
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if m.size > MAX_FILE:
                    raise SourceError(msg.M("src.too_big", size=m.size, name=name))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tf.extractfile(m).read())
                target.chmod(0o644)
        if not (tmp / "app.toml").exists():
            raise SourceError(msg.M("src.no_app_toml", short=sha[:8]))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(dest, ignore_errors=True)          # 以前失敗留下的半份
        os.replace(tmp, dest)
    except (tarfile.TarError, OSError) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise SourceError(msg.M("src.extract_failed", err=e)) from None
    except SourceError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest
