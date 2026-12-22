"""photo.library 的網路來源：HTTP 客戶端（有禮貌）與 Wikimedia Commons 提供者。

提供者是一個很小的介面，之後要加 Unsplash 之類的，照這個形狀再寫一個類別、登記進 PROVIDERS 就好：
  name                  登記的名字（主機設定 EDGEWEAVE_PHOTO_WEB_PROVIDER 選用哪一個，預設 commons）
  list_titles(query)    候選清單（一串不透明的 id／標題，空字串 query＝預設精選風景）；結果會被快取一天
  describe(ids)         把幾個 id 換成 Candidate（寬高、縮圖網址、作者、授權、來源頁）；一次請求
  fetch(candidate)      下載縮圖的位元組（不抓原圖）；一次請求
  usable(candidate)     這張值不值得下載（點陣圖、解析度、長寬比、有授權資訊）
  rank(candidate)       越小越優先（橫幅優先：長寬比接近 5:3）

禮貌：User-Agent 固定是通用名稱（不放任何個人資訊）、每個請求都帶 maxlag、請求之間至少隔 min_interval 秒、
被要求等（maxlag／429／503 的 Retry-After）就等一次，再失敗就放棄（呼叫端退回本機照片），並且冷卻一段時間（Retry-After，上限
15 分鐘）不再送任何請求——Wikimedia 對只有通用 UA 的客戶端限流很嚴，被擋了就退讓，不要連環敲。
"""
import html
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

USER_AGENT = "EdgeWeave-photo-frame/0.1"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
DEFAULT_CATEGORIES = ("Category:Featured_pictures_of_landscapes", "Category:Quality_images_of_landscapes")
IMAGE_HOSTS = ("upload.wikimedia.org", "thumb.wikimedia.org")
BITMAP_MIMES = ("image/jpeg", "image/png", "image/webp")
THUMB_WIDTH = 1600                  # iiurlwidth：要縮圖，不抓原圖
MIN_WIDTH, MIN_HEIGHT = 1600, 800   # 原圖的解析度下限（縮圖才有 1600 寬、不用放大）
MIN_ASPECT, MAX_ASPECT = 1.3, 2.4   # 太方、太細長（全景）的不要
TARGET_ASPECT = 5 / 3               # 800×480
MAX_DOWNLOAD = 12 * 1024 * 1024
MAX_LAG = 5                         # maxlag 參數（秒）：伺服器忙就不要打擾它
RETRY_WAIT_CAP = 30                 # 伺服器叫我們等多久都不會超過這個（一次）
COOLDOWN_CAP = 15 * 60              # 重試後還是被擋（429／503／maxlag）：這段時間內完全不再送請求（上限）；沒給 Retry-After 就 5 分鐘
DEFAULT_COOLDOWN = 5 * 60
DESCRIBE_BATCH = 8
MAX_CATEGORIES = 6                  # 一次整理候選清單最多走幾個分類（含子分類）
MAX_SUBCATS = 2                     # 每個分類最多往下走幾個子分類（隨機挑）
CATEGORY_DEPTH = 1                  # 子分類的深度上限
MAX_PAGES_PER_CATEGORY = 2          # 頂層分類最多翻幾頁（每頁 500）；子分類只讀第一頁
MAX_LIST_REQUESTS = 8               # 整理一次候選清單的請求上限（一天一次；Wikimedia 對沒有聯絡資訊的 UA 限流很嚴，所以少）


class WebPhotoError(Exception):
    """網路來源失敗（斷網、API 錯誤、沒有可用的照片）。呼叫端退回本機資料夾。"""


@dataclass
class Candidate:
    id: str                 # 提供者自己的識別（Commons：File:xxx.jpg）
    width: int
    height: int
    mime: str
    thumb_url: str
    page_url: str           # 來源頁（授權與作者在這裡查得到）
    author: str
    license: str
    license_url: str = ""

    def credit(self):
        return "%s｜%s｜%s" % (self.author or "（作者不詳）", self.license or "（授權不詳）", self.page_url)


class Http:
    """有禮貌的 HTTP：固定 UA、請求之間隔 min_interval 秒、maxlag／429／503 等一次、全部錯誤都包成 WebPhotoError。
    opener、sleep、clock 可換（測試不打外網、不真的睡）。requests 是已送出的請求數。"""

    def __init__(self, user_agent=USER_AGENT, timeout=20, min_interval=3.0, sleep=time.sleep, clock=time.monotonic, opener=None):
        self.user_agent = user_agent
        self.timeout = timeout
        self.min_interval = min_interval
        self._sleep, self._clock = sleep, clock
        self._open = opener or urllib.request.urlopen
        self._last = None
        self._cooldown_until = None
        self.requests = 0

    def _pace(self):
        if self._last is not None:
            wait = self.min_interval - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)

    def _request(self, url, max_bytes, hosts=None):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or (hosts is not None and parts.hostname not in hosts):
            raise WebPhotoError("不接受的網址：%s" % parts.hostname)
        if self._cooldown_until is not None and self._clock() < self._cooldown_until:
            raise WebPhotoError("伺服器要我們先退讓，還要等 %d 秒" % (self._cooldown_until - self._clock()))
        for attempt in (0, 1):
            self._pace()
            self._last = self._clock()
            self.requests += 1
            req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    body = resp.read(max_bytes + 1)
                    retry = resp.headers.get("Retry-After") if resp.headers else None
            except urllib.error.HTTPError as e:
                after = e.headers.get("Retry-After") if e.headers else None
                if e.code in (429, 503) and attempt == 0:
                    self._sleep(self._retry_wait(after))
                    continue
                if e.code in (429, 503):
                    self._back_off(after)
                raise WebPhotoError("HTTP %s" % e.code) from None
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise WebPhotoError("連不上：%s" % getattr(e, "reason", e)) from None
            if len(body) > max_bytes:
                raise WebPhotoError("回應太大（超過 %d bytes）" % max_bytes)
            return body, retry
        raise WebPhotoError("伺服器忙（重試後仍失敗）")

    def _back_off(self, retry_after):
        try:
            wait = min(COOLDOWN_CAP, max(1.0, float(retry_after)))
        except (TypeError, ValueError):
            wait = DEFAULT_COOLDOWN
        self._cooldown_until = self._clock() + wait

    @staticmethod
    def _retry_wait(value):
        try:
            return max(1, min(RETRY_WAIT_CAP, float(value)))
        except (TypeError, ValueError):
            return 5

    def get_json(self, url, params):
        import json
        params = dict(params, format="json", formatversion="2", maxlag=str(MAX_LAG))
        full = url + "?" + urllib.parse.urlencode(params)
        for attempt in (0, 1):
            body, retry = self._request(full, 4 * 1024 * 1024)
            try:
                data = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise WebPhotoError("API 回的不是 JSON") from None
            err = data.get("error") if isinstance(data, dict) else None
            if err and err.get("code") == "maxlag" and attempt == 0:
                self._sleep(self._retry_wait(retry))
                continue
            if err and err.get("code") == "maxlag":
                self._back_off(retry)
            if err:
                raise WebPhotoError("API 錯誤：%s" % err.get("code", "unknown"))
            return data
        raise WebPhotoError("API 忙線（maxlag），稍後再試")

    def get_bytes(self, url, max_bytes=MAX_DOWNLOAD):
        return self._request(url, max_bytes, hosts=IMAGE_HOSTS)[0]


_TAG = re.compile(r"<[^<>]*>")


def _text(value):
    """extmetadata 的值是 HTML（作者常是 <a>）：去標籤、還原字元、壓空白。"""
    return " ".join(html.unescape(_TAG.sub("", value or "")).split())


class CommonsProvider:
    name = "commons"

    def __init__(self, http, categories=DEFAULT_CATEGORIES, rng=None, api=COMMONS_API):
        import random
        self.http = http
        self.categories = tuple(categories)
        self.rng = rng or random.Random()
        self.api = api

    # ------------------------------------------------------------ 候選清單

    def list_titles(self, query):
        query = (query or "").strip()
        titles = self._search(query) if query else self._walk()
        titles = sorted(set(titles))
        if not titles:
            raise WebPhotoError("沒有候選照片（%s）" % (("搜尋「%s」沒有結果" % query) if query else "預設分類是空的"))
        return titles

    def _search(self, query):
        """list=search：每個預設分類各搜一次（incategory 不支援一次列兩個分類）。filetype:bitmap 排掉 SVG、PDF 等。"""
        if '"' in query or "\\" in query:
            raise WebPhotoError("搜尋字不能含引號")
        out, budget = [], MAX_LIST_REQUESTS
        for cat in self.categories:
            name = cat.split(":", 1)[1].replace("_", " ")
            data = self.http.get_json(self.api, {"action": "query", "list": "search", "srnamespace": "6", "srlimit": "50",
                                                 "srsearch": '%s filetype:bitmap incategory:"%s"' % (query, name)})
            budget -= 1
            out += [m["title"] for m in data.get("query", {}).get("search", []) if m.get("title", "").startswith("File:")]
            if budget <= 0:
                break
        return out

    def _walk(self):
        """分類（含子分類，深度與數量都有上限）裡的檔案。一個請求同時拿到檔案和子分類。"""
        out, queue, seen, requests = [], [(c, 0) for c in self.categories], set(), 0
        while queue and len(seen) < MAX_CATEGORIES and requests < MAX_LIST_REQUESTS:
            cat, depth = queue.pop(0)
            if cat in seen:
                continue
            seen.add(cat)
            subs, cont = [], None
            for _ in range(MAX_PAGES_PER_CATEGORY if depth == 0 else 1):
                params = {"action": "query", "list": "categorymembers", "cmtitle": cat, "cmtype": "file|subcat", "cmlimit": "500"}
                if cont:
                    params["cmcontinue"] = cont
                data = self.http.get_json(self.api, params)
                requests += 1
                for m in data.get("query", {}).get("categorymembers", []):
                    if m.get("ns") == 6:
                        out.append(m["title"])
                    elif m.get("ns") == 14:
                        subs.append(m["title"])
                cont = (data.get("continue") or {}).get("cmcontinue")
                if not cont or requests >= MAX_LIST_REQUESTS:
                    break
            if depth < CATEGORY_DEPTH and subs:
                for s in self.rng.sample(subs, min(MAX_SUBCATS, len(subs))):
                    queue.append((s, depth + 1))
        return out

    # ------------------------------------------------------------ 單張

    def describe(self, ids):
        out = []
        for i in range(0, len(ids), DESCRIBE_BATCH):
            chunk = ids[i:i + DESCRIBE_BATCH]
            data = self.http.get_json(self.api, {
                "action": "query", "prop": "imageinfo", "titles": "|".join(chunk), "iiurlwidth": str(THUMB_WIDTH),
                "iiprop": "url|size|mime|extmetadata",
                "iiextmetadatafilter": "Artist|LicenseShortName|LicenseUrl"})
            for page in data.get("query", {}).get("pages", []):
                info = (page.get("imageinfo") or [None])[0]
                if not info or "thumburl" not in info:
                    continue
                meta = info.get("extmetadata") or {}
                out.append(Candidate(
                    id=page.get("title", ""), width=int(info.get("width") or 0), height=int(info.get("height") or 0),
                    mime=info.get("mime", ""), thumb_url=info["thumburl"],
                    page_url=info.get("descriptionurl", ""),
                    author=_text((meta.get("Artist") or {}).get("value")),
                    license=_text((meta.get("LicenseShortName") or {}).get("value")),
                    license_url=_text((meta.get("LicenseUrl") or {}).get("value"))))
        return out

    @staticmethod
    def usable(c):
        if c.mime not in BITMAP_MIMES or not c.thumb_url or not c.license:
            return False
        if c.width < MIN_WIDTH or c.height < MIN_HEIGHT or c.height <= 0:
            return False
        return MIN_ASPECT <= c.width / c.height <= MAX_ASPECT

    @staticmethod
    def rank(c):
        return abs(math.log((c.width / c.height) / TARGET_ASPECT))

    def fetch(self, c):
        return self.http.get_bytes(c.thumb_url)


PROVIDERS = {"commons": CommonsProvider}
