"""上線的版本從 git 取出來：版本＝git commit，取出的是那個 commit 裡的 <apps 資料夾>/<name>/（工作區與外掛是 apps/，範例是 examples/），不是工作目錄。

只用 `git rev-parse／log／archive／status`，這些都不會動到工作目錄與索引（SPEC-DEPLOY「上線的是版本」）。
repo 參數可以是 git repo 的路徑（app 在它的 apps/ 底下），或帶 .repo、.prefix 的來源物件（plugins.sources.AppSource：app 放在 repo 裡的哪個資料夾）。
取出的檔案放進狀態目錄（hub/deploystate.py），之後工作目錄怎麼改都不影響線上。
"""
import io
import os
import re
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
EXCLUDE_DIRS = {"shots", "design", "fixtures", ".vibe"}        # 驗收圖、設計稿、測試資料、對話紀錄：上線不需要
MAX_FILE = 4 * 1024 * 1024
GIT_TIMEOUT = 30


class SourceError(Exception):
    pass


def _rp(repo):
    """(git repo 路徑, app 資料夾在 repo 裡的相對路徑)。"""
    if hasattr(repo, "prefix"):
        return Path(repo.repo), repo.prefix
    return Path(repo), "apps"


def check_app_name(name):
    if not isinstance(name, str) or not APP_NAME_RE.match(name):
        raise SourceError("小專案名稱不合法：%r（只能是英數字、- _）" % (name,))
    return name


def git(repo, *args, timeout=GIT_TIMEOUT, binary=False):
    try:
        r = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise SourceError("git 執行失敗：%s" % e) from None
    if r.returncode != 0:
        raise SourceError("git %s 失敗：%s" % (args[0], r.stderr.decode("utf-8", "replace").strip()[:300]))
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def resolve(repo, app, version=None):
    """回傳完整的 commit sha。沒指定版本＝最近一次動過 apps/<app>/ 的 commit（和小專案無關的 commit 不算新版本）。"""
    check_app_name(app)
    repo, prefix = _rp(repo)
    path = prefix + "/" + app
    if version in (None, ""):
        sha = git(repo, "log", "-1", "--format=%H", "--", path).strip()
        if not sha:
            raise SourceError("%s 還沒有任何 commit（上線的是版本，請先 commit）" % path)
    else:
        if not re.match(r"^[A-Za-z0-9._/@~^-]{1,200}$", str(version)) or str(version).startswith("-"):
            raise SourceError("版本寫法不合法：%r" % (version,))
        try:
            sha = git(repo, "rev-parse", "--verify", "--quiet", str(version) + "^{commit}").strip()
        except SourceError:
            raise SourceError("找不到版本 %s（要是這個 repo 裡的 commit）" % version) from None
    try:
        git(repo, "cat-file", "-e", "%s:%s/app.toml" % (sha, path))
    except SourceError:
        raise SourceError("版本 %s 裡沒有 %s/app.toml" % (sha[:8], path)) from None
    return sha


def subject(repo, sha):
    repo, _ = _rp(repo)
    try:
        return git(repo, "log", "-1", "--format=%s", sha).strip()
    except SourceError:
        return ""


def commit_time(repo, sha):
    repo, _ = _rp(repo)
    try:
        return int(git(repo, "log", "-1", "--format=%ct", sha).strip())
    except (SourceError, ValueError):
        return None


def log(repo, app, limit=20):
    """最近動過 apps/<app>/ 的 commit，新的在前。"""
    check_app_name(app)
    repo, prefix = _rp(repo)
    out = git(repo, "log", "-%d" % max(1, min(int(limit), 200)), "--format=%H%x1f%ct%x1f%s", "--", prefix + "/" + app)
    rows = []
    for line in out.splitlines():
        parts = line.split("\x1f", 2)
        if len(parts) == 3:
            rows.append({"version": parts[0], "short": parts[0][:8], "at": int(parts[1]), "subject": parts[2]})
    return rows


def dirty(repo, app):
    """工作目錄裡 apps/<app>/ 有沒有還沒 commit 的改動（有的話它們不會上線）。"""
    check_app_name(app)
    repo, prefix = _rp(repo)
    return bool(git(repo, "status", "--porcelain", "--", prefix + "/" + app).strip())


def content_ids(repo, app, shas):
    """每個 commit 裡「會上線的內容」的指紋：{sha: id}。只算 apps/<app>/ 底下會被取出來的檔案（不含 shots／design／fixtures／.vibe），
    所以只改了縮圖或設計稿的 commit 和上一版算同一個內容；vibe「回到這一版」產生的新 commit 也會和原本那一版算同一個內容。"""
    import hashlib
    check_app_name(app)
    repo, base = _rp(repo)
    prefix = "%s/%s/" % (base, app)
    out = {}
    for sha in dict.fromkeys(shas):
        try:
            raw = git(repo, "ls-tree", "-r", "-z", sha, "--", prefix.rstrip("/"))
        except SourceError:
            continue
        h = hashlib.sha1()
        for ent in sorted(x for x in raw.split("\0") if x):
            meta, _, path = ent.partition("\t")
            rel = path[len(prefix):] if path.startswith(prefix) else path
            if rel.split("/", 1)[0] in EXCLUDE_DIRS:
                continue
            h.update(("%s %s\0" % (rel, meta.split()[2] if len(meta.split()) > 2 else "")).encode("utf-8"))
        out[sha] = h.hexdigest()
    return out


def app_exists_in_tree(repo, app):
    path, prefix = _rp(repo)
    return (path / prefix / app / "app.toml").exists()


def list_apps(repo):
    """repo 裡所有小專案（還沒上線的也要讓平台看得到）：id、說明、標籤、最新可上線版本。

    summary／tags 讀工作目錄的 app.toml（純顯示用，上線只認 commit 裡的）。
    version 是最近動過 apps/<app>/ 的 commit，沒有就是還沒 commit，不能上線。
    讀不出來的不隱藏：id 照目錄名，summary 說明原因。
    """
    path, prefix = _rp(repo)
    base = path / prefix
    out = []
    if not base.is_dir():
        return out
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        app = d.name
        if not APP_NAME_RE.match(app):
            continue
        summary, tags = "", []
        toml_path = d / "app.toml"
        if toml_path.is_file():
            try:
                meta = tomllib.loads(toml_path.read_text(encoding="utf-8"))
                summary = meta.get("summary", "") if isinstance(meta.get("summary", ""), str) else ""
                tags = meta.get("tags", []) if isinstance(meta.get("tags", []), list) else []
            except (OSError, tomllib.TOMLDecodeError, ValueError):
                summary = "（app.toml 讀不出來）"
        else:
            summary = "（還沒有 app.toml）"
        try:
            rows = log(repo, app, 1)
            version = rows[0]["short"] if rows else None
        except SourceError:
            version = None
        out.append({"id": app, "summary": summary, "tags": tags, "version": version})
    return out


def extract(repo, app, sha, dest):
    """把 sha 裡的 apps/<app>/ 取出到 dest（已存在就不動：版本內容不會變）。回傳 dest。
    先取到暫存資料夾再改名，中途失敗不會留下半份。只收一般檔案；路徑跳出 apps/<app>/ 或有符號連結都整份拒絕。"""
    check_app_name(app)
    repo, base = _rp(repo)
    dest = Path(dest)
    if (dest / "app.toml").exists():
        return dest
    prefix = "%s/%s/" % (base, app)
    raw = git(repo, "archive", "--format=tar", sha, "--", prefix.rstrip("/"), binary=True, timeout=120)
    tmp = dest.with_name(dest.name + ".tmp-%d" % os.getpid())
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
            for m in tf.getmembers():
                name = m.name
                if m.isdir() and name.rstrip("/") in (base, prefix.rstrip("/")):
                    continue
                if not name.startswith(prefix) or ".." in Path(name).parts:
                    raise SourceError("版本裡有不合法的路徑：%s" % name)
                rel = Path(name[len(prefix):])
                if m.issym() or m.islnk() or not (m.isreg() or m.isdir()):
                    raise SourceError("版本裡有不是一般檔案的項目（符號連結等）：%s" % name)
                if rel.parts and rel.parts[0] in EXCLUDE_DIRS:
                    continue
                target = tmp / rel
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if m.size > MAX_FILE:
                    raise SourceError("檔案太大（%d bytes）：%s" % (m.size, name))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tf.extractfile(m).read())
                target.chmod(0o644)
        if not (tmp / "app.toml").exists():
            raise SourceError("版本 %s 裡沒有 app.toml" % sha[:8])
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(dest, ignore_errors=True)          # 以前失敗留下的半份
        os.replace(tmp, dest)
    except (tarfile.TarError, OSError) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise SourceError("取出版本失敗：%s" % e) from None
    except SourceError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest
