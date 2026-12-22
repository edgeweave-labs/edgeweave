"""photo.library 的核心：一個資料夾裡的照片，隨機不重複（輪完才洗牌重來），轉成螢幕的 image 元素。

app 不碰檔案系統（沙箱沒有 io）；資料夾由主機這一側設定：環境變數 EDGEWEAVE_PHOTOS_DIR，沒設就是
~/Pictures/edgeweave-frame/。轉圖的規則在 cli/imageconv.py（和 `weave image` 同一份）。

來源（next 的 source 參數）：local（預設，上面的資料夾）或 web（網路來源，核心在 hostnode/photoweb_source.py，提供者在
hostnode/photoweb.py，預設 Wikimedia Commons；query 是搜尋關鍵字，空字串＝精選風景）。web 斷網、API 錯誤或沒有可用的照片時
退回本機資料夾，結果的 source 寫實際用的來源、note 寫原因。
"""
import logging
import random
import shutil
import tempfile
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from cli import imageconv
from hostnode import photoweb, photoweb_source
from plugins import offers

EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")
DEFAULT_DIR = "~/Pictures/edgeweave-frame"
log = logging.getLogger("edgeweave.photos")
SOURCES = ("local", "web")
MAX_PIXELS = 100_000_000          # 比這個大的圖不開（解壓縮炸彈）


def photos_dir():
    return offers.own_path("EDGEWEAVE_PHOTOS_DIR", DEFAULT_DIR, "photos")


def list_photos(folder):
    """資料夾裡的圖檔（依檔名排序；不遞迴、不跟符號連結出資料夾）。資料夾不存在就是空的。"""
    try:
        names = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in EXTENSIONS and p.is_file())
    except OSError:
        return []
    return names


class PhotoLibrary:
    def __init__(self, folder=None, rng=None, web=None, owns_folder=False):
        """web：photoweb_source.WebPhotoSource（測試放假的）；不給就在第一次用到 web 時依主機設定建立。
        owns_folder：資料夾是這個物件建的暫存資料夾，close() 時刪掉。"""
        self.folder = Path(folder) if folder is not None else photos_dir()
        self._owns_folder = owns_folder
        self.rng = rng or random.Random()
        self._web = web
        self.bag = []                  # 這一輪還沒出現過的檔名（洗過的）
        self.last = None

    def total(self):
        return len(list_photos(self.folder))

    def close(self):
        if self._owns_folder:
            shutil.rmtree(self.folder, ignore_errors=True)
            self._owns_folder = False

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

    def web(self):
        if self._web is None:
            self._web = photoweb_source.from_environment()
        return self._web

    def next(self, width, height, palette, panel_rgb=None, fit="cover", dither="photo", source=None, query=None):
        """回傳結果 dict（契約 photo.library.next 的 result）。壞掉的圖跳過、試下一張，全壞才回錯誤。
        source＝web 時先試網路來源，失敗就退回本機（結果的 source、note 說明）。"""
        palette = list(palette)
        source = source or "local"
        try:
            imageconv.bpp_for(len(palette))
            if fit not in imageconv.FITS or dither not in imageconv.DITHERS:
                raise imageconv.ImageConvError("fit 只能是 cover、contain；dither 只能是 photo、fs、none")
            if source not in SOURCES:
                raise imageconv.ImageConvError("source 只能是 %s" % "、".join(SOURCES))
        except imageconv.ImageConvError as e:
            return {"ok": False, "error": "bad_args: %s" % e}
        note = None
        if source == "web":
            try:
                r = self.web().next(width, height, palette, panel_rgb, fit, dither, query or "")
                r.pop("score", None)
                r["source"] = "web"
                return r
            except Exception as e:           # 任何原因（斷網、API 錯誤、沒有可用的照片、意外）都退回本機，相框不能因此空白
                note = "web 來源失敗，退回本機：%s" % (e if isinstance(e, photoweb.WebPhotoError) else "%s: %s" % (type(e).__name__, e))
                log.warning(note)
        r = self._next_local(width, height, palette, panel_rgb, fit, dither)
        if r.get("ok"):
            r["source"] = "local"
        if note:
            r["note"] = note if r.get("ok") else "%s；本機也沒有照片：%s" % (note, r.get("error"))
        return r

    def _next_local(self, width, height, palette, panel_rgb, fit, dither):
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


class _NoWeb:
    def next(self, *a, **kw):
        raise photoweb.WebPhotoError("沙箱不連網")


def sandbox_library(count=4):
    """模擬場、上線前的模擬檢查、示範用：幾張程式畫出來的測試圖（漸層、色塊、圓），不是真實照片、不讀主機的照片資料夾、不連網。"""
    from PIL import ImageChops, ImageDraw
    folder = Path(tempfile.mkdtemp(prefix="edgeweave-sandbox-photos-"))
    ramp = Image.linear_gradient("L").resize((800, 480))              # 由上到下的漸層（很快，不逐點算）
    side = ramp.transpose(Image.Transpose.ROTATE_90).resize((800, 480))
    for i in range(count):
        r = ImageChops.offset(side, i * 160, 0)
        g = ramp if i % 2 == 0 else ImageChops.invert(ramp)
        b = ImageChops.add(ImageChops.invert(side), ImageChops.offset(ramp, 0, i * 60))
        im = Image.merge("RGB", (r, g, b))
        d = ImageDraw.Draw(im)
        d.ellipse((100 + i * 90, 80, 300 + i * 90, 280), fill=(230, 40 + i * 30, 40))
        d.rectangle((420, 260 + i * 15, 740, 440), outline=(250, 250, 250), width=6)
        im.save(folder / ("generated-%02d.png" % i))
    return PhotoLibrary(folder, rng=random.Random(7), web=_NoWeb(), owns_folder=True)
