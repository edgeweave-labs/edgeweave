"""正式場的狀態目錄：哪些小專案上線、哪一版、綁到誰、設定覆寫、最近上線過的版本。放在 repo 以外，重啟後全部還在。

    <state>/state.json        唯一的狀態檔（原子寫入：寫暫存檔、fsync、改名）
    <state>/hub.lock          一個狀態目錄同時只能有一個正式場 Hub（flock）
    <state>/hub.json          這次執行的連線資訊（127.0.0.1、port、token、pid；0600），weave deploy 讀它
    <state>/versions/<app>/<sha>/   上線的版本：從 git commit 取出的 apps/<app>/（唯讀使用）
    <state>/evidence/<app>/   從節點讀回的畫面（PNG）
    <state>/checks/           模擬檢查的結果（同一版、同規格不重跑）
    <state>/logs/             trace（trace-<時間>.jsonl，保留最近幾份）

預設 ~/.local/state/edgeweave/；環境變數 EDGEWEAVE_STATE_DIR 或 --state-dir 可換。測試一律用 /var/tmp 底下的暫存目錄。
"""
import fcntl
import json
import os
import time
from pathlib import Path

SCHEMA = 1
LOG_KEEP = 7


class StateError(Exception):
    pass


class StateLocked(StateError):
    pass


def default_state_dir():
    env = os.environ.get("EDGEWEAVE_STATE_DIR")
    return Path(env).expanduser() if env else Path.home() / ".local" / "state" / "edgeweave"


def empty_state():
    return {"schema": SCHEMA, "deployments": {}, "nodes": {}, "seq": 0, "schedules": {}}


class StateDir:
    def __init__(self, path=None):
        self.path = Path(path).expanduser() if path else default_state_dir()
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        for sub in ("versions", "evidence", "checks", "logs"):
            (self.path / sub).mkdir(exist_ok=True, mode=0o700)
        self._lock_fd = None

    # ---- 路徑

    @property
    def state_file(self):
        return self.path / "state.json"

    @property
    def hub_file(self):
        return self.path / "hub.json"

    def version_dir(self, app, sha):
        return self.path / "versions" / app / sha

    def evidence_dir(self, app):
        return self.path / "evidence" / app

    def check_file(self, key):
        return self.path / "checks" / (key + ".json")

    def new_trace_path(self):
        logs = self.path / "logs"
        p = logs / ("trace-%s.jsonl" % time.strftime("%Y%m%d-%H%M%S"))
        old = sorted(logs.glob("trace-*.jsonl"))
        for f in old[:max(0, len(old) - LOG_KEEP + 1)]:
            try:
                f.unlink()
            except OSError:
                pass
        return p

    # ---- 鎖

    def lock(self):
        """一個狀態目錄只能有一個 Hub。拿不到就說清楚是誰在用。"""
        fd = os.open(self.path / "hub.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            who = ""
            try:
                who = os.pread(fd, 64, 0).decode().strip()
            except OSError:
                pass
            os.close(fd)
            raise StateLocked("狀態目錄 %s 已經有一個正式場 Hub 在用（行程 %s）" % (self.path, who or "不明")) from None
        os.ftruncate(fd, 0)
        os.pwrite(fd, str(os.getpid()).encode(), 0)
        self._lock_fd = fd

    def unlock(self):
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None

    # ---- 讀寫

    def load(self):
        """回傳狀態 dict。檔案不存在＝全新的正式場。檔案壞了或版本太新就直接報錯，不默默重來（重來會讓線上的東西全部消失）。"""
        p = self.state_file
        if not p.exists():
            return empty_state()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise StateError("狀態檔 %s 讀不了（%s）。不會自動重建；先備份它再處理。" % (p, e)) from None
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise StateError("狀態檔 %s 的格式版本是 %r，這份程式只認得 %d" % (p, isinstance(data, dict) and data.get("schema"), SCHEMA))
        for k, v in empty_state().items():
            data.setdefault(k, v)
        return data

    def save(self, data):
        tmp = self.state_file.with_name("state.json.tmp-%d" % os.getpid())
        raw = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state_file)
