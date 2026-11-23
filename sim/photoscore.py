"""六色電子紙「這張照片轉出來好不好看」的簡單分數（純函式，沒有檔案、沒有網路）。

做法：把照片縮成一張小圖（寬 SCORE_WIDTH），用面板的實拍色直接取最近色（不抖動，抖動的雜訊會讓每張都看起來很碎），
再從這張「面板上的樣子」算三件事，每件 0 到 1，加權平均成分數：
  chroma   有顏色的像素（palette 裡飽和度夠高的色，例如紅黃綠藍）佔多少；灰白一片的照片轉出來只剩黑白，沒有看頭
  contrast 亮度的標準差；整張糊成同一個明度（霧、純白雪地、全黑夜景）轉出來是一塊髒面
  calm     構圖不要太碎：相鄰像素換色的比例。太碎（樹葉、人群、細密圖案）在 6 色上只會變成雜訊
  bright   平均亮度：整張暗（夜景、洞穴、深林）在電子紙上只剩髒髒的紅綠點，所以也是乘數（亮度太低扣分）
  variety  最大的單一顏色不要佔太多（整張一個色塊＝轉出來就是一塊色，不是照片）；它是乘數，不是加分項：
           分數 ＝ 加權平均 × (0.4 ＋ 0.6 × variety) × (0.4 ＋ 0.6 × bright)
色盤是從 spec.palette／panel_rgb 讀的，不寫死色名；「有顏色」由 RGB 的飽和度判斷。
"""
from cli import imageconv

SCORE_WIDTH = 96            # 計分用的小圖寬度（高度依螢幕長寬比）
CHROMA_SAT = 0.45           # 飽和度（(max-min)/max）超過這個才算有顏色的色
CHROMA_TARGET = 0.22        # 有顏色的像素佔到這個比例就拿滿分
CONTRAST_TARGET = 65.0      # 亮度標準差（0–255）到這個就拿滿分
EDGE_CALM = 0.12            # 相鄰像素換色的比例低於這個＝夠平靜，滿分
EDGE_BUSY = 0.42            # 高於這個＝太碎，零分
WEIGHTS = (0.40, 0.30, 0.30)    # chroma、contrast、calm
DOMINANT_OK = 0.60          # 最大單色的比例低於這個＝夠多樣，variety 滿分
DOMINANT_BAD = 0.95         # 高於這個＝幾乎一個色塊，variety 零分
LUMA_DARK = 50.0            # 平均亮度（0–255）低於這個＝太暗，bright 零分
LUMA_OK = 100.0             # 高於這個＝夠亮，bright 滿分
THRESHOLD = 0.60            # 低於這個分數就換一張


def _clamp01(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def _saturation(rgb):
    hi, lo = max(rgb), min(rgb)
    return 0.0 if hi == 0 else (hi - lo) / hi


def _luma(rgb):
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def score(im, palette, panel_rgb=None, size=(800, 480), fit="cover"):
    """回傳 (分數 0–1, 細項 dict)。size 是最後要畫的尺寸（決定長寬比與 cover 裁切）。"""
    w, h = size
    sw = SCORE_WIDTH
    sh = max(8, round(sw * h / w))
    _, _, idx = imageconv.to_indices(im, list(palette), panel_rgb, (sw, sh), fit, "none")
    colors = imageconv.target_colors(list(palette), panel_rgb)
    chromatic = [_saturation(c) >= CHROMA_SAT and max(c) >= 80 for c in colors]
    lum = [_luma(c) for c in colors]
    n = len(idx)
    chroma_frac = sum(1 for v in idx if chromatic[v]) / n
    mean = sum(lum[v] for v in idx) / n
    std = (sum((lum[v] - mean) ** 2 for v in idx) / n) ** 0.5
    diff = total = 0
    for y in range(sh):
        row = y * sw
        for x in range(sw - 1):
            total += 1
            diff += idx[row + x] != idx[row + x + 1]
        if y + 1 < sh:
            for x in range(sw):
                total += 1
                diff += idx[row + x] != idx[row + sw + x]
    edge = diff / total if total else 0.0
    dominant = max(idx.count(i) for i in set(idx)) / n
    parts = {
        "chroma": round(_clamp01(chroma_frac / CHROMA_TARGET), 3),
        "contrast": round(_clamp01(std / CONTRAST_TARGET), 3),
        "calm": round(_clamp01((EDGE_BUSY - edge) / (EDGE_BUSY - EDGE_CALM)), 3),
        "variety": round(_clamp01((DOMINANT_BAD - dominant) / (DOMINANT_BAD - DOMINANT_OK)), 3),
        "bright": round(_clamp01((mean - LUMA_DARK) / (LUMA_OK - LUMA_DARK)), 3),
        "chroma_frac": round(chroma_frac, 3), "luma_std": round(std, 1), "edge": round(edge, 3), "dominant": round(dominant, 3), "luma_mean": round(mean, 1),
    }
    base = WEIGHTS[0] * parts["chroma"] + WEIGHTS[1] * parts["contrast"] + WEIGHTS[2] * parts["calm"]
    return round(base * (0.4 + 0.6 * parts["variety"]) * (0.4 + 0.6 * parts["bright"]), 3), parts
