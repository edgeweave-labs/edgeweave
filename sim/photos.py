"""photo.library 的核心：一個資料夾裡的照片，隨機不重複（輪完才洗牌重來），轉成螢幕的 image 元素。

app 不碰檔案系統（沙箱沒有 io）；資料夾由 host 主機這一側設定：環境變數 EDGEWEAVE_PHOTOS_DIR，沒設就是
~/Pictures/edgeweave-frame/。轉圖的規則在 cli/imageconv.py（和 `weave image` 同一份）。
"""
import os
import random
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from cli import imageconv

EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")
DEFAULT_DIR = "~/Pictures/edgeweave-frame"
MAX_PIXELS = 100_000_000          # 比這個大的圖不開（解壓縮炸彈）


def photos_dir():
    return Path(os.environ.get("EDGEWEAVE_PHOTOS_DIR") or DEFAULT_DIR).expanduser()


def list_photos(folder):
    """資料夾裡的圖檔（依檔名排序；不遞迴、不跟符號連結出資料夾）。資料夾不存在就是空的。"""
    try:
        names = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in EXTENSIONS and p.is_file())
    except OSError:
        return []
    return names


class PhotoLibrary:
    def __init__(self, folder=None, rng=None):
        self.folder = Path(folder) if folder is not None else photos_dir()
        self.rng = rng or random.Random()
        self.bag = []                  # 這一輪還沒出現過的檔名（洗過的）
        self.last = None

    def total(self):
        return len(list_photos(self.folder))

    def _draw(self):
        """抽下一張：袋子空了才重新洗牌；重新洗牌時避開上一張剛出現的（輪與輪的交界不連續出同一張）。"""
        files = list_photos(self.folder)
        names = {p.name: p for p in files}
        self.bag = [n for n in self.bag if n in names]       # 檔案被刪了就拿掉
        if not self.bag:
            self.bag = sorted(names)
            self.rng.shuffle(self.bag)
            if len(self.bag) > 1 and self.bag[-1] == self.last:
                self.bag[0], self.bag[-1] = self.bag[-1], self.bag[0]
        if not self.bag:
            return None, len(files)
        name = self.bag.pop()
        self.last = name
        return names[name], len(files)

    def next(self, width, height, palette, panel_rgb=None, fit="cover", dither="fs"):
        """回傳結果 dict（契約 photo.library.next 的 result）。壞掉的圖跳過、試下一張，全壞才回錯誤。"""
        palette = list(palette)
        try:
            imageconv.bpp_for(len(palette))
            if fit not in imageconv.FITS or dither not in imageconv.DITHERS:
                raise imageconv.ImageConvError("fit 只能是 cover、contain；dither 只能是 fs、none")
        except imageconv.ImageConvError as e:
            return {"ok": False, "error": "bad_args: %s" % e}
        total = len(list_photos(self.folder))
        if total == 0:
            return {"ok": False, "error": "no_photos: 資料夾 %s 裡沒有圖檔（%s）" % (self.folder, "、".join(EXTENSIONS))}
        skipped = []
        for _ in range(total):
            path, total = self._draw()
            if path is None:
                break
            try:
                with Image.open(path) as im:
                    if im.width * im.height > MAX_PIXELS:
                        raise imageconv.ImageConvError("圖太大")
                    el = imageconv.convert(im, palette, panel_rgb, (width, height), fit, dither)
            except (OSError, UnidentifiedImageError, imageconv.ImageConvError, Image.DecompressionBombError) as e:
                skipped.append("%s（%s）" % (path.name, e))
                continue
            return {"ok": True, "name": path.name, "total": total, "w": el["w"], "h": el["h"], "bpp": el["bpp"],
                    "bits": el["bits"]}
        return {"ok": False, "error": "bad_photos: 資料夾裡的圖都打不開：%s" % "；".join(skipped[:3])}
