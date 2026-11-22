"""測試用的照片：全部用 Pillow 現畫（漸層、色塊、簡單風景），不抓網路圖片、不放進 repo。"""
from PIL import Image, ImageDraw


def landscape(w=1600, h=1200):
    """天空漸層、太陽、遠山、近山、湖：顏色涵蓋六色螢幕的每一色附近，又有大片漸層可以看抖動。"""
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    horizon = int(h * 0.62)
    for y in range(horizon):
        t = y / horizon
        d.line([(0, y), (w, y)], fill=(int(70 + 170 * t), int(130 + 100 * t), int(220 + 20 * t)))
    d.ellipse([int(w * 0.68), int(h * 0.12), int(w * 0.68) + int(h * 0.2), int(h * 0.12) + int(h * 0.2)], fill=(250, 215, 60))
    d.polygon([(0, horizon), (int(w * 0.2), int(h * 0.38)), (int(w * 0.45), horizon)], fill=(120, 120, 150))
    d.polygon([(int(w * 0.3), horizon), (int(w * 0.62), int(h * 0.3)), (int(w * 0.95), horizon)], fill=(90, 100, 140))
    d.polygon([(0, horizon), (int(w * 0.15), int(h * 0.5)), (int(w * 0.5), horizon)], fill=(50, 140, 70))
    for y in range(horizon, h):
        t = (y - horizon) / (h - horizon)
        d.line([(0, y), (w, y)], fill=(int(40 + 20 * t), int(120 - 40 * t), int(200 - 60 * t)))
    d.rectangle([int(w * 0.55), int(h * 0.75), int(w * 0.62), int(h * 0.82)], fill=(200, 50, 60))
    return im


def gradient(w, h, c1=(20, 60, 160), c2=(240, 200, 60)):
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(c1, c2)))
    return im


def blocks(w, h):
    """左右兩半：左半純紅、右半上黃下綠；用來驗證 cover 裁邊、contain 補白後每一塊落在哪。"""
    im = Image.new("RGB", (w, h), (196, 50, 58))
    d = ImageDraw.Draw(im)
    d.rectangle([w // 2, 0, w, h // 2], fill=(230, 200, 40))
    d.rectangle([w // 2, h // 2, w, h], fill=(60, 140, 75))
    return im
