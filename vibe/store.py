"""一個小專案的 vibe 紀錄（<工作區>/<名稱>/.vibe/，不進 git）和版本（git commit，在這個小專案自己的 repo 裡）。

.vibe/
  meta.json      顯示名稱、session id、狀態、最後一句話…
  chat.json      對話：使用者的話、白話進度、設計稿、版本、結果（工作台顯示用）
  versions.json  版本：序號 → commit、使用者那句話、成不成功、縮圖
  shots/         每個版本當時從模擬節點讀回的畫面
  designs/       agent 交出的設計稿圖
  raw/           每一次 agent 呼叫的原始輸出（展開才看）
  needs.json     「這需要平台先支援 X」的待辦
版本就是 git commit：每一輪一個，訊息是使用者那句話。「回到這一版」是產生一個新的版本把內容還原，不改寫歷史。
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
import weakref
from pathlib import Path

from hub import appicons, apptext

_LOCKS = weakref.WeakKeyDictionary()
_EDITED = {}                     # app folder -> (when its repository last moved, what `edited` answered)
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")


def now():
    return time.time()


def git_lock():
    """每個事件迴圈一把鎖（測試會開很多個迴圈）。"""
    loop = asyncio.get_running_loop()
    lk = _LOCKS.get(loop)
    if lk is None:
        lk = _LOCKS[loop] = asyncio.Lock()
    return lk


def _write_json(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class Store:
    def __init__(self, root, name):
        if not NAME_RE.match(name):
            raise ValueError("小專案名稱不合法：%r" % name)
        self.root, self.name = Path(root), name
        self.app_dir = self.root / name
        self.dir = self.app_dir / ".vibe"
        self._chat = None
        self._versions = None
        self._meta = None

    # ------------------------------------------------------------------ 基本

    def exists(self):
        return (self.app_dir / "app.toml").exists()

    def words(self, lang=None):
        """The app's title, mark and sentence (app.toml, hub/apptext.py) and its icon (hub/appicons.py). An app.toml without a `name` has the title the agent gave it (`weave vibe title`), then its id."""
        try:
            raw = tomllib.loads((self.app_dir / "app.toml").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        return {**apptext.in_lang(apptext.filled({"name": self.meta.get("title")}, raw), self.app_dir.name, lang), "icon": appicons.describe(self.app_dir, raw)}

    def edited(self):
        """The newest commit of the app's own repository: {"at", "text"}, or None. It also knows what was changed without a sentence. Asked again only when the repository moved."""
        try:
            sig = (self.app_dir / ".git" / "logs" / "HEAD").stat().st_mtime_ns
        except OSError:
            return None
        got = _EDITED.get(self.app_dir)
        if got is None or got[0] != sig:
            r = subprocess.run(["git", "log", "-1", "--format=%ct%n%s"], cwd=self.app_dir, capture_output=True, text=True, encoding="utf-8", errors="replace")
            at, _, text = r.stdout.strip().partition("\n")
            got = _EDITED[self.app_dir] = (sig, {"at": int(at), "text": text} if r.returncode == 0 and at.isdigit() else None)
        return got[1]

    def init(self):
        for d in ("shots", "designs", "raw"):
            (self.dir / d).mkdir(parents=True, exist_ok=True)
        gi = self.dir / ".gitignore"
        if not gi.exists():
            gi.write_text("*\n", encoding="utf-8")           # 紀錄不進 git：資料夾自己把自己排除

    def path(self, *parts):
        p = self.dir.joinpath(*parts)
        return p

    def safe_file(self, rel):
        """對外提供 .vibe 底下的檔案（圖）：只准 shots／designs／raw 裡真實存在的檔案。"""
        base = self.dir.resolve()
        try:
            p = (self.dir / rel).resolve()
            p.is_file()
        except (ValueError, OSError):            # no name of a file
            return None
        if base not in p.parents or p.relative_to(base).parts[0] not in ("shots", "designs", "raw") or not p.is_file():
            return None
        return p

    # ------------------------------------------------------------------ meta

    @property
    def meta(self):
        if self._meta is None:
            self._meta = _read_json(self.dir / "meta.json", {})
        return self._meta

    def save_meta(self, **kw):
        self.meta.update(kw)
        self.meta["updated"] = now()
        self.init()
        _write_json(self.dir / "meta.json", self.meta)


    # ------------------------------------------------------------------ 對話

    @property
    def chat(self):
        if self._chat is None:
            self._chat = _read_json(self.dir / "chat.json", [])
        return self._chat

    def _save_chat(self):
        self.init()
        _write_json(self.dir / "chat.json", self.chat)

    def add(self, kind, **fields):
        e = {"id": (self.chat[-1]["id"] + 1) if self.chat else 1, "t": now(), "kind": kind}
        e.update(fields)
        self.chat.append(e)
        self._save_chat()
        return e

    def patch(self, entry_id, **fields):
        for e in self.chat:
            if e["id"] == entry_id:
                e.update(fields)
                self._save_chat()
                return e
        return None

    def last(self, kind):
        for e in reversed(self.chat):
            if e["kind"] == kind:
                return e
        return None

    # ------------------------------------------------------------------ 版本

    @property
    def versions(self):
        if self._versions is None:
            self._versions = _read_json(self.dir / "versions.json", [])
        return self._versions

    def add_version(self, **fields):
        n = (self.versions[-1]["n"] + 1) if self.versions else (0 if fields.get("baseline") else 1)
        v = {"n": n, "t": now()}
        v.update(fields)
        self.versions.append(v)
        self.dir.mkdir(parents=True, exist_ok=True)
        _write_json(self.dir / "versions.json", self.versions)
        return v

    def version(self, n):
        return next((v for v in self.versions if v["n"] == n), None)

    def save_thumbs(self, n, shots):
        """shots：[{node, png}]（check 讀回的畫面檔）→ 複製成這個版本的縮圖，回傳 [{node, file}]。"""
        out = []
        self.init()
        for s in shots:
            if not s.get("png") or not Path(s["png"]).is_file():
                continue
            fn = "v%d-%s.png" % (n, s["node"])
            shutil.copyfile(s["png"], self.dir / "shots" / fn)
            out.append({"node": s["node"], "file": "shots/" + fn, "width": s.get("width"), "height": s.get("height"),
                        "refresh": s.get("refresh")})
        return out

    # ------------------------------------------------------------------ 平台待辦

    def needs(self):
        return _read_json(self.dir / "needs.json", [])

    def add_need(self, what, why=""):
        items = self.needs()
        if not any(i["what"] == what for i in items):
            items.append({"what": what, "why": why, "t": now(), "app": self.name})
            self.dir.mkdir(parents=True, exist_ok=True)
            _write_json(self.dir / "needs.json", items)
        return items


# ---------------------------------------------------------------------- git（每個小專案一個 repo；工作區本身不是 repo）

async def git(cwd, *args, check=True, input=None):
    p = await asyncio.create_subprocess_exec("git", *args, cwd=str(cwd), stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.PIPE if input else None)
    out, err = await p.communicate(input.encode() if input else None)
    if check and p.returncode != 0:
        raise RuntimeError("git %s 失敗：%s" % (" ".join(args[:2]), err.decode("utf-8", "replace").strip()))
    return p.returncode, out.decode("utf-8", "replace")


async def is_repo_root(app_dir):
    rc, out = await git(app_dir, "rev-parse", "--show-toplevel", check=False)
    return rc == 0 and Path(out.strip()).resolve() == Path(app_dir).resolve()


async def ensure_repo(app_dir):
    """app 資料夾要是自己的 git repo（最上層）。不是的話（手動放進工作區的資料夾）就 git init、把現有內容記成第一個 commit，
    不然 git 會去動外面的 repo。回傳是不是這次才建的。身分用使用者自己的 git 設定。"""
    if await is_repo_root(app_dir):
        return False
    await git(app_dir, "init", "-q")
    gi = Path(app_dir) / ".gitignore"
    have = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    if ".vibe/" not in have:
        gi.write_text("\n".join(have + [".vibe/"]) + "\n", encoding="utf-8")
    await git(app_dir, "add", "-A")
    await git(app_dir, "commit", "-q", "-m", "匯入既有的 %s" % Path(app_dir).name)
    return True


async def head(app_dir):
    _, out = await git(app_dir, "rev-parse", "HEAD")
    return out.strip()


def _siblings(root, name):
    """工作區裡這個小專案以外、自己有 git repo 的資料夾。"""
    root = Path(root)
    return [d for d in sorted(root.iterdir()) if d.is_dir() and d.name != name and (d / ".git").exists()] if root.is_dir() else []


async def dirty_outside(root, name):
    """工作區裡這個小專案以外有「變動」的路徑 → 內容指紋：別的小專案的 repo 有變動的檔案（<小專案>/<路徑>），
    以及工作區最上層多出來的東西（不是 repo 的資料夾或檔案；out、bin、.agents、AGENTS.md 是工作台自己的，不算）。用來比對一輪前後有沒有越界的變動。"""
    items = {}
    for e in sorted(Path(root).iterdir()) if Path(root).is_dir() else []:
        if e.name in (name, "out", "bin", ".agents", "AGENTS.md") or (e.is_dir() and (e / ".git").exists()):
            continue
        try:
            fp = "dir" if e.is_dir() and not e.is_symlink() else hashlib.sha1(e.read_bytes()).hexdigest()
        except OSError:
            fp = "unreadable"
        items[e.name] = {"status": "??", "fp": fp}
    for d in _siblings(root, name):
        _, out = await git(d, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        parts = out.split("\0")
        i = 0
        while i < len(parts):
            ent = parts[i]
            i += 1
            if len(ent) < 4:
                continue
            status, path = ent[:2], ent[3:]
            if status[0] in "RC" and i < len(parts):
                i += 1                       # 改名／複製：下一段是原路徑
            p = d / path
            try:
                if p.is_dir() and not p.is_symlink():
                    fp = "dir"               # 例如 submodule 的目錄
                else:
                    fp = hashlib.sha1(p.read_bytes()).hexdigest() if p.exists() or p.is_symlink() else "gone"
            except OSError:
                fp = "unreadable"
            items["%s/%s" % (d.name, path)] = {"status": status, "fp": fp}
    return items


async def undo_outside(root, before, after):
    """把「一輪之後多出來或又被改過」的越界變動還原。回傳 (還原了哪些, 還原不了哪些)。"""
    fixed, stuck = [], []
    for path, a in after.items():
        b = before.get(path)
        if b is not None and b == a:
            continue
        if b is not None:
            stuck.append(path)           # 這一輪之前就已經有人改過，原樣不知道，不亂還原
            continue
        app, _, rel = path.partition("/")
        p = Path(root) / path
        if a["status"] == "??":              # 沒進版控的新東西：直接拿掉
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                else:
                    p.unlink()
                fixed.append(path)
            except OSError:
                stuck.append(path)
        else:
            rc, _ = await git(Path(root) / app, "checkout", "HEAD", "--", rel, check=False)
            (fixed if rc == 0 else stuck).append(path)
    return fixed, stuck


async def has_changes(app_dir):
    _, out = await git(app_dir, "status", "--porcelain=v1", "--untracked-files=all")
    return bool(out.strip())


async def commit_app(app_dir, message):
    """把這個小專案的變動做成一個 commit（在它自己的 repo 裡）。沒有變動回傳 None，否則回傳 commit。"""
    async with git_lock():
        if not await has_changes(app_dir):
            return None
        await git(app_dir, "add", "-A")
        rc, _ = await git(app_dir, "diff", "--cached", "--quiet", check=False)
        if rc == 0:
            return None
        msg = " ".join(message.split())[:200] or "更新 %s" % Path(app_dir).name
        await git(app_dir, "commit", "-q", "-m", msg)
        return await head(app_dir)


async def last_commit_of(app_dir):
    _, out = await git(app_dir, "log", "-1", "--format=%H", check=False)
    return out.strip() or None


async def restore_app(app_dir, sha):
    """把這個小專案的內容還原成 sha 當時的樣子（不動 .vibe、不動歷史）。"""
    async with git_lock():
        _, tree = await git(app_dir, "ls-tree", "-r", "--name-only", sha)
        keep = set(l for l in tree.splitlines() if l)
        _, cur = await git(app_dir, "ls-files")
        for f in cur.splitlines():
            if f and f not in keep:
                await git(app_dir, "rm", "-q", "-f", "--", f)
        if keep:
            await git(app_dir, "checkout", sha, "--", ".")
        await git(app_dir, "clean", "-fdq", check=False)
