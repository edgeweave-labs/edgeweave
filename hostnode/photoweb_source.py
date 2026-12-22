"""photo.library 的網路來源核心：從提供者（hostnode/photoweb.py）挑一張、轉成螢幕的 image 元素。

重點：
- 不存成相簿。暫存目錄（預設 ~/.cache/edgeweave/photo-web/，EDGEWEAVE_PHOTO_WEB_DIR 可換）頂層只留兩張圖：
  current（目前這張）和 next（預先抓好的下一張）；換圖時舊的 current 直接刪。分數太低被換掉的圖也立刻刪。
  候選清單（只有標題）快取一天，放在 candidates/ 子目錄；credits.jsonl 只記作者、授權、來源頁（最多 200 行）。
- 每次換圖約 1–3 個請求：next 已經抓好就 0 個（轉圖後在背景預先抓下一張：1 次查資料＋1 次下載）。
- 分數（hostnode/photoscore.py）低於門檻就換一張，最多嘗試 max_tries 次；都不到門檻就用其中最高分的。
- 任何網路／API 問題都丟 WebPhotoError，由 PhotoLibrary 退回本機資料夾。
"""
import hashlib
import json
import logging
import os
import random
import threading
import time
from collections import deque
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from cli import imageconv
from hostnode import photoscore, photoweb
from plugins import offers

log = logging.getLogger("edgeweave.photoweb")

DEFAULT_CACHE = "~/.cache/edgeweave/photo-web"
LIST_TTL = 24 * 3600
BATCH = 6                    # 一次查資料看幾張候選（挑長寬比最接近的先下載）
MAX_TRIES = 3                # 分數太低最多換幾次
MAX_DESCRIBE_ROUNDS = 3      # 找不到可用照片時最多重查幾輪
BUDGET_SECONDS = 50          # 一次換圖（含預先抓）最多花這麼久，超過就放棄、退回本機（Hub 的 RPC 逾時是 90 秒）
SEEN_MEMORY = 300
CREDITS_KEEP = 200
EXTS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_PIXELS = 100_000_000


def cache_dir():
    return offers.own_path("EDGEWEAVE_PHOTO_WEB_DIR", DEFAULT_CACHE, "photo-web")


def _unlink(path):
    try:
        if path is not None:
            Path(path).unlink()
    except OSError:
        pass


class WebPhotoSource:
    def __init__(self, provider, directory=None, rng=None, clock=time.time, max_tries=MAX_TRIES,
                 threshold=photoscore.THRESHOLD, background=True, mono=time.monotonic, budget=BUDGET_SECONDS):
        self.provider = provider
        self.dir = Path(directory) if directory is not None else cache_dir()
        self.rng = rng or random.Random()
        self.clock = clock
        self.max_tries = max_tries
        self.threshold = threshold
        self.background = background           # False：預先抓下一張就在換圖的呼叫裡做完（測試用）
        self.lock = threading.RLock()
        self.pool = []                         # 已查過資料、等著下載的候選（依長寬比排序）
        self.pool_query = None
        self.seen = deque(maxlen=SEEN_MEMORY)
        self.staged = None                     # (query, Candidate, 檔案路徑)：預先抓好的下一張
        self.current = None                    # 目前這張的檔案
        self.thread = None
        self.last_error = None
        self.mono, self.budget = mono, budget
        self._deadline = None
        self._sweep()

    def _sweep(self):
        """重啟後清掉上一個行程留下的 current／next／best／.part：暫存目錄不會越積越多。"""
        try:
            for p in self.dir.iterdir():
                if p.is_file() and p.stem.split(".")[0] in ("current", "next", "best"):
                    _unlink(p)
        except OSError:
            pass

    # ------------------------------------------------------------ 候選清單（快取）

    def _titles(self, query):
        key = hashlib.sha1(("%s\0%s" % (self.provider.name, query)).encode("utf-8")).hexdigest()[:16]
        path = self.dir / "candidates" / ("%s.json" % key)
        cached = None
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if cached and self.clock() - cached.get("fetched", 0) < LIST_TTL and cached.get("titles"):
            return cached["titles"]
        try:
            titles = self.provider.list_titles(query)
        except photoweb.WebPhotoError:
            if cached and cached.get("titles"):       # 更新失敗：用過期的清單，總比沒有好
                log.warning("候選清單更新失敗，沿用舊的")
                return cached["titles"]
            raise
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"fetched": self.clock(), "query": query, "titles": titles}, ensure_ascii=False), encoding="utf-8")
        return titles

    def total(self, query):
        try:
            return len(self._titles(query))
        except photoweb.WebPhotoError:
            return 0

    # ------------------------------------------------------------ 抓一張到暫存

    def _refill(self, query):
        titles = self._titles(query)
        unseen = [t for t in titles if t not in self.seen] or titles
        sample = self.rng.sample(unseen, min(BATCH, len(unseen)))
        self.seen.extend(sample)
        found = [c for c in self.provider.describe(sample) if self.provider.usable(c)]
        self.pool = sorted(found, key=self.provider.rank)
        self.pool_query = query

    def _download(self, query):
        """下載一張到 next.<ext>，回傳 (Candidate, 路徑)。"""
        if self.pool_query != query:
            self.pool, self.pool_query = [], query
        for _ in range(MAX_DESCRIBE_ROUNDS):
            self._check_budget()
            if not self.pool:
                self._refill(query)
            while self.pool:
                self._check_budget()
                cand = self.pool.pop(0)
                data = self.provider.fetch(cand)
                self.dir.mkdir(parents=True, exist_ok=True)
                path = self.dir / ("next" + EXTS.get(cand.mime, ".img"))
                tmp = path.with_name(path.name + ".part")
                tmp.write_bytes(data)
                os.replace(tmp, path)
                try:
                    with Image.open(path) as im:
                        im.verify()
                    return cand, path
                except (OSError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError):
                    _unlink(path)                     # 壞檔：丟掉，換下一張
        raise photoweb.WebPhotoError("找不到可用的照片")

    def _check_budget(self):
        if self._deadline is not None and self.mono() > self._deadline:
            raise photoweb.WebPhotoError("花太久（超過 %d 秒），放棄這次" % self.budget)

    def _discard_staged(self):
        if self.staged:
            _unlink(self.staged[2])
        self.staged = None

    # ------------------------------------------------------------ 換圖

    def next(self, width, height, palette, panel_rgb=None, fit="cover", dither="photo", query=""):
        """回傳 dict：name、w、h、bpp、bits、credit、score、total。失敗丟 WebPhotoError。"""
        query = (query or "").strip()
        palette = list(palette)
        with self.lock:
            self._deadline = self.mono() + self.budget
            if self.staged and self.staged[0] != query:
                self._discard_staged()
            best = None                                   # (分數, Candidate, 路徑)
            chosen = None
            for _ in range(self.max_tries):
                if self.staged:
                    cand, path = self.staged[1], self.staged[2]
                    self.staged = None
                else:
                    try:
                        cand, path = self._download(query)
                    except photoweb.WebPhotoError:
                        if best is None:
                            raise
                        break                                  # 再下載失敗（斷網、花太久）：已經有一張分數較高但不到門檻的，就用它
                try:
                    with Image.open(path) as im:
                        if im.width * im.height > MAX_PIXELS:
                            raise ValueError("圖太大")
                        sc, parts = photoscore.score(im, palette, panel_rgb, (width, height), fit)
                except (OSError, UnidentifiedImageError, ValueError, Image.DecompressionBombError) as e:
                    log.warning("照片 %s 打不開（%s），換一張", cand.id, e)
                    _unlink(path)
                    continue
                log.info("候選 %s 分數 %.2f %s", cand.id, sc, parts)
                if sc >= self.threshold:
                    chosen = (sc, cand, path)
                    break
                if best is None or sc > best[0]:
                    if best:
                        _unlink(best[2])
                    best = (sc, cand, self._park(path))
                else:
                    _unlink(path)
            if chosen is None:
                chosen, best = best, None
            if chosen is None:
                raise photoweb.WebPhotoError("下載的照片都打不開")
            if best:
                _unlink(best[2])
            sc, cand, path = chosen
            cur = self.dir / ("current" + path.suffix)
            _unlink(self.current)
            os.replace(path, cur)
            self.current = cur
            try:
                with Image.open(cur) as im:
                    el = imageconv.convert(im, palette, panel_rgb, (width, height), fit, dither)
            except (OSError, UnidentifiedImageError, imageconv.ImageConvError) as e:
                raise photoweb.WebPhotoError("轉圖失敗：%s" % e) from None
            self._record(cand, sc, query)
            total = self.total(query)
            result = {"ok": True, "name": cand.id.split(":", 1)[-1], "total": total, "w": el["w"], "h": el["h"],
                      "bpp": el["bpp"], "bits": el["bits"], "credit": cand.credit(), "score": sc}
        self._start_prefetch(query)
        return result

    def _park(self, path):
        """分數最高但還沒到門檻的候選先放到 best.<ext>（讓出 next.<ext> 給下一張下載）。"""
        dest = path.with_name("best" + path.suffix)
        os.replace(path, dest)
        return dest

    # ------------------------------------------------------------ 預先抓下一張

    def _prefetch(self, query):
        with self.lock:
            if self.staged and self.staged[0] == query:
                return
            self._discard_staged()
            self._deadline = self.mono() + self.budget
            try:
                cand, path = self._download(query)
                self.staged = (query, cand, path)
            except photoweb.WebPhotoError as e:
                self.last_error = str(e)
                log.warning("預先抓下一張失敗：%s", e)

    def _start_prefetch(self, query):
        if not self.background:
            self._prefetch(query)
            return
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._prefetch, args=(query,), name="photo-web-prefetch", daemon=True)
        self.thread.start()

    def wait(self, timeout=30):
        """等預先抓取結束（測試用）。"""
        t = self.thread
        if t:
            t.join(timeout)

    # ------------------------------------------------------------ 授權記錄

    def _record(self, cand, sc, query):
        line = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.clock())), "title": cand.id, "author": cand.author,
                "license": cand.license, "license_url": cand.license_url, "page": cand.page_url, "score": sc, "query": query}
        log.info("換圖：%s", json.dumps(line, ensure_ascii=False))
        path = self.dir / "credits.jsonl"
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            lines = (lines + [json.dumps(line, ensure_ascii=False)])[-CREDITS_KEEP:]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as e:
            log.warning("寫不進授權記錄：%s", e)


def from_environment():
    """主機這一側的設定：EDGEWEAVE_PHOTO_WEB_PROVIDER（預設 commons）。"""
    name = os.environ.get("EDGEWEAVE_PHOTO_WEB_PROVIDER") or "commons"
    cls = photoweb.PROVIDERS.get(name)
    if cls is None:
        raise photoweb.WebPhotoError("未知的網路照片來源 %r（可用：%s）" % (name, "、".join(sorted(photoweb.PROVIDERS))))
    return WebPhotoSource(cls(photoweb.Http()))
