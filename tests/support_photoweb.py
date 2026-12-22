"""網路照片來源的測試替身：假的 Wikimedia Commons（不打外網）。

FakeCommons 的介面和 hostnode.photoweb.Http 一樣（get_json、get_bytes、requests），所以 CommonsProvider、WebPhotoSource、
PhotoLibrary、整個 app 都跑真的程式，只有最底下的網路換成這個。縮圖用 Pillow 現畫（不放進 repo）。
"""
import io
import urllib.parse

from PIL import Image

from hostnode import photoweb
from tests.support_photos import gradient, landscape

THUMB_HOST = "https://upload.wikimedia.org/wikipedia/commons/thumb/"


def jpeg(im):
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def good(seed=0):
    """六色螢幕上好看的（有顏色、有對比、不碎）。seed 讓每張的位元組不同。"""
    return jpeg(landscape(640 + seed, 384))


def flat():
    """整片灰：轉出來是一塊色，分數很低。"""
    return jpeg(Image.new("RGB", (640, 384), (128, 128, 128)))


class FakeCommons:
    def __init__(self):
        self.files = {}          # 標題 -> dict
        self.categories = {}     # 分類標題 -> {"files": [標題], "subcats": [分類標題]}
        self.requests = []       # (種類, 參數或網址)
        self.fail = None         # 設成例外 → 每個請求都丟它（斷網）
        self.api_error = None    # 設成 code 字串 → get_json 丟 WebPhotoError

    # ---- 建資料
    def add(self, title, w=5000, h=3000, mime="image/jpeg", data=None, author="Some Author", license="CC BY-SA 4.0", cats=(), tags=""):
        title = "File:" + title
        self.files[title] = {"w": w, "h": h, "mime": mime, "data": data if data is not None else good(len(self.files)),
                             "author": author, "license": license, "tags": tags}
        for c in cats:
            self.categories.setdefault(c, {"files": [], "subcats": []})["files"].append(title)
        return title

    def category(self, name, subcats=()):
        self.categories.setdefault(name, {"files": [], "subcats": []})["subcats"] += list(subcats)

    # ---- 與 photoweb.Http 同介面
    def get_json(self, url, params):
        if self.fail:
            raise self.fail
        self.requests.append(("json", dict(params)))
        if self.api_error:
            raise photoweb.WebPhotoError("API 錯誤：%s" % self.api_error)
        if params.get("list") == "categorymembers":
            cat = self.categories.get(params["cmtitle"], {"files": [], "subcats": []})
            members = []
            if "subcat" in params["cmtype"]:
                members += [{"ns": 14, "title": c} for c in cat["subcats"]]
            if "file" in params["cmtype"]:
                members += [{"ns": 6, "title": t} for t in cat["files"]]
            return {"query": {"categorymembers": members}}
        if params.get("list") == "search":
            q = params["srsearch"]
            word = q.split(" ")[0].lower()
            cat = q.split('incategory:"')[1].rstrip('"').replace(" ", "_")
            inside = self.categories.get("Category:" + cat, {"files": []})["files"]
            hits = [t for t in inside if word in (t + " " + self.files[t]["tags"]).lower() and self.files[t]["mime"] != "image/svg+xml"]
            return {"query": {"search": [{"title": t} for t in hits]}}
        if params.get("prop") == "imageinfo":
            pages = []
            for t in params["titles"].split("|"):
                f = self.files.get(t)
                if f is None:
                    pages.append({"title": t, "missing": True})
                    continue
                pages.append({"title": t, "imageinfo": [{
                    "width": f["w"], "height": f["h"], "mime": f["mime"],
                    "thumburl": THUMB_HOST + urllib.parse.quote(t[5:]) + "/1600px",
                    "descriptionurl": "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(t.replace(" ", "_")),
                    "extmetadata": {"Artist": {"value": f["author"]}, "LicenseShortName": {"value": f["license"]},
                                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"}}}]})
            return {"query": {"pages": pages}}
        raise AssertionError("測試沒料到的請求：%r" % (params,))

    def get_bytes(self, url, max_bytes=photoweb.MAX_DOWNLOAD):
        if self.fail:
            raise self.fail
        self.requests.append(("bytes", url))
        title = "File:" + urllib.parse.unquote(url[len(THUMB_HOST):].split("/")[0])
        return self.files[title]["data"]

    def count(self, kind=None):
        return len([r for r in self.requests if kind in (None, r[0])])


def landscape_commons(n=8):
    """預設分類裡 n 張好看的橫幅照片。"""
    fc = FakeCommons()
    for c in photoweb.DEFAULT_CATEGORIES:
        fc.category(c)
    for i in range(n):
        fc.add("Scene %d.jpg" % i, cats=[photoweb.DEFAULT_CATEGORIES[i % 2]], tags="sea mountain" if i % 2 else "snow")
    return fc
