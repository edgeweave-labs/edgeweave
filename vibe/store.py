"""一個小專案的 vibe 紀錄（apps/<名稱>/.vibe/，不進 git）和版本（git commit，只動 apps/<名稱>/）。

.vibe/
  meta.json      顯示名稱、目標、session id、狀態、最後一句話…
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
import time
import weakref
from pathlib import Path

_LOCKS = weakref.WeakKeyDictionary()
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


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
        self.app_dir = self.root / "apps" / name
        self.dir = self.app_dir / ".vibe"
        self._chat = None
        self._versions = None
        self._meta = None

    # ------------------------------------------------------------------ 基本

    def exists(self):
        return (self.app_dir / "app.toml").exists()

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
        p = (self.dir / rel).resolve()
        base = self.dir.resolve()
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


# ---------------------------------------------------------------------- git（只動 apps/<名稱>/）

async def git(root, *args, check=True, input=None):
    p = await asyncio.create_subprocess_exec("git", *args, cwd=str(root), stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.PIPE if input else None)
    out, err = await p.communicate(input.encode() if input else None)
    if check and p.returncode != 0:
        raise RuntimeError("git %s 失敗：%s" % (" ".join(args[:2]), err.decode("utf-8", "replace").strip()))
    return p.returncode, out.decode("utf-8", "replace")


async def head(root):
    _, out = await git(root, "rev-parse", "HEAD")
    return out.strip()


async def dirty_outside(root, name):
    """apps/ 以外所有「有變動」的路徑 → 內容指紋。用來比對一輪前後有沒有越界的變動。"""
    _, out = await git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    items = {}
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
        if path.startswith("apps/"):
            continue
        p = Path(root) / path
        try:
            if p.is_dir() and not p.is_symlink():
                fp = "dir"               # 例如 submodule 的目錄
            else:
                fp = hashlib.sha1(p.read_bytes()).hexdigest() if p.exists() or p.is_symlink() else "gone"
        except OSError:
            fp = "unreadable"
        items[path] = {"status": status, "fp": fp}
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
        p = Path(root) / path
        if a["status"] == "??":
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                else:
                    p.unlink()
                fixed.append(path)
            except OSError:
                stuck.append(path)
        else:
            rc, _ = await git(root, "checkout", "HEAD", "--", path, check=False)
            (fixed if rc == 0 else stuck).append(path)
    return fixed, stuck


async def has_changes(root, name):
    _, out = await git(root, "status", "--porcelain=v1", "--untracked-files=all", "--", "apps/%s" % name)
    return bool(out.strip())


async def commit_app(root, name, message):
    """把 apps/<名稱>/ 的變動做成一個 commit（只含這個路徑）。沒有變動回傳 None，否則回傳 commit。"""
    async with git_lock():
        if not await has_changes(root, name):
            return None
        await git(root, "add", "-A", "--", "apps/%s" % name)
        rc, _ = await git(root, "diff", "--cached", "--quiet", "--", "apps/%s" % name, check=False)
        if rc == 0:
            return None
        msg = " ".join(message.split())[:200] or "更新 %s" % name
        await git(root, "commit", "-q", "-m", msg, "--", "apps/%s" % name)
        return await head(root)


async def last_commit_of(root, name):
    _, out = await git(root, "log", "-1", "--format=%H", "--", "apps/%s" % name, check=False)
    return out.strip() or None


async def restore_app(root, name, sha):
    """把 apps/<名稱>/ 的內容還原成 sha 當時的樣子（不動 .vibe、不動歷史）。"""
    async with git_lock():
        _, tree = await git(root, "ls-tree", "-r", "--name-only", sha, "--", "apps/%s" % name)
        keep = set(l for l in tree.splitlines() if l)
        _, cur = await git(root, "ls-files", "--", "apps/%s" % name)
        for f in cur.splitlines():
            if f and f not in keep:
                await git(root, "rm", "-q", "-f", "--", f)
        if keep:
            await git(root, "checkout", sha, "--", "apps/%s" % name)
        await git(root, "clean", "-fdq", "--", "apps/%s" % name, check=False)
