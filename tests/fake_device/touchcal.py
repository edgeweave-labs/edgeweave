"""觸控軸的轉換（input.touch 的 calibration_*）：晶片的原始座標 → 螢幕座標。契約見 contract/capabilities.toml，
C 版在 firmware/node_core/touch_cal.h（同一條規則，tests/test_touch_calibration.py 逐點比對）。

旗標 {swap, flip_x, flip_y}：
  1. swap＝false：螢幕 x 取 raw_x、y 取 raw_y；swap＝true：x 取 raw_y、y 取 raw_x。
  2. 各自夾進螢幕範圍（x 0..width-1、y 0..height-1）。
  3. flip_x／flip_y＝true：該軸鏡射（x → width-1-x、y → height-1-y）。
預設（沒人校準過）是 3.49 的 v0.1.9 映射：swap＝false、flip_x＝true、flip_y＝false（sx＝639－原始 x、sy＝原始 y）。
"""
DEFAULT = {"swap": False, "flip_x": True, "flip_y": False}
KEYS = ("swap", "flip_x", "flip_y")


def valid(flags):
    return isinstance(flags, dict) and set(flags) == set(KEYS) and all(isinstance(flags[k], bool) for k in KEYS)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def apply(flags, raw_x, raw_y, width, height):
    """原始座標 → 螢幕座標（和 C 的 ew_tcal_apply 同一條規則）。"""
    a, b = (raw_y, raw_x) if flags["swap"] else (raw_x, raw_y)
    a, b = _clamp(a, 0, width - 1), _clamp(b, 0, height - 1)
    return (width - 1 - a if flags["flip_x"] else a), (height - 1 - b if flags["flip_y"] else b)


def invert(flags, x, y, width, height):
    """apply 的反方向：這塊硬體（它的轉換是 flags）上，手指真的在螢幕 (x, y) 時晶片會回報的原始座標。
    (x, y) 在螢幕範圍內時 apply(flags, *invert(flags, x, y, ...), ...) == (x, y)。給節點和測試重現「真實的觸控硬體」用。"""
    x, y = _clamp(x, 0, width - 1), _clamp(y, 0, height - 1)
    a = width - 1 - x if flags["flip_x"] else x
    b = height - 1 - y if flags["flip_y"] else y
    return (b, a) if flags["swap"] else (a, b)
