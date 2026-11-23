"""白話名稱：能力種類、錯誤規則、事件裡的用詞。只管「怎麼說」，規則本身仍以契約和渲染器為準；
沒有登記的種類原樣顯示 kind，不會壞。"""

KIND_ZH = {
    "display.scene": "螢幕", "display.backlight": "背光", "input.button": "按鈕", "input.touch": "觸控", "sense.temperature": "溫度計",
    "sense.humidity": "濕度計", "sense.battery": "電量", "actuator.led": "LED", "audio.tone": "蜂鳴器",
    "raster.text": "中文點陣化", "ai.llm": "AI 語言模型", "net.http": "網路代理", "photo.library": "照片資料夾", "host.actions": "主機動作", "ha.entity": "Home Assistant", "ha.control": "Home Assistant 控制", "sim.control": "模擬控制",
}

KIND_ORDER = ["display.scene", "display.backlight", "input.button", "input.touch", "sense.temperature", "sense.humidity",
              "sense.battery", "actuator.led", "audio.tone", "raster.text", "ai.llm", "net.http", "photo.library", "host.actions", "sim.control"]

SENSOR_ZH = {"sense.temperature": "溫度", "sense.humidity": "濕度", "sense.battery": "電量"}

# 渲染器的規則名 → 「第 N 個元素＋原因」的短句（C 端也有一份完整中文，這份是時間軸用的口語版）
RULE_ZH = {
    "bad_spec": "螢幕規格本身不合理",
    "too_many_elements": "元素太多",
    "bad_background": "背景色不在調色盤內",
    "unknown_kind": "是不認得的種類",
    "missing_field": "缺少必要的欄位",
    "unknown_color": "用了這塊螢幕沒有的顏色",
    "unknown_tier": "用了這塊螢幕沒有的字級",
    "bad_utf8": "文字不是合法的 UTF-8",
    "glyph_missing": "有螢幕字型裡沒有的字（中文要用 raster.text）",
    "non_positive_size": "寬或高不是正數",
    "out_of_bounds": "超出螢幕邊界",
    "too_few_points": "折線的點數不足",
    "too_many_points": "折線的點太多",
    "bad_stroke": "線寬不合法",
    "mask_too_large": "遮罩太大",
    "mask_size_mismatch": "遮罩的資料長度和寬高對不上",
    "fb_too_small": "畫布太小",
    "bad_radius": "圓角半徑不合法（0–8，不能大於短邊的一半）",
    "image_unsupported": "這塊螢幕不收圖片",
    "bad_bpp": "圖片的 bpp 要是 1、2 或 4",
    "image_too_large": "圖片太大",
    "image_size_mismatch": "圖片的資料長度和寬高對不上",
    "bad_pixel_index": "圖片有像素超出調色盤",
}

KIND_ELEMENT_ZH = {"text": "文字", "rect": "方塊", "polyline": "折線", "mask": "遮罩圖", "image": "圖片"}

STATE_ZH = {"running": "執行中", "waiting": "等能力上線", "stopped": "已停止", "failed": "出錯了"}


def kind_zh(kind):
    if kind in KIND_ZH:
        return KIND_ZH[kind]
    try:
        import contract
        return contract.load()["capabilities"].get(kind, {}).get("label") or kind      # 外掛的能力在 contract.toml 自己寫 label
    except Exception:  # noqa: BLE001
        return kind


def rule_zh(code):
    return RULE_ZH.get(code, code)


def palette_zh(palette):
    names = {"white": "白", "black": "黑", "red": "紅", "yellow": "黃", "green": "綠", "blue": "藍", "gray": "灰"}
    return "".join(names.get(c, c) for c in palette)


def spec_zh(kind, spec):
    """能力規格的一句白話。"""
    if kind == "display.scene":
        refresh = "快速刷新" if spec.get("refresh") == "fast" else "整頁慢速刷新"
        mono = len(spec["palette"]) == 2
        return "%d×%d　%s%s　%s%s" % (spec["width"], spec["height"], "單色" if mono else "%d 色" % len(spec["palette"]),
                                      "（" + palette_zh(spec["palette"]) + "）", refresh, "　會睡覺" if spec.get("sleepy") else "") + ("　自己發光" if spec.get("emissive") else "")
    if kind == "input.touch":
        return "%d×%d 觸控面板" % (spec["width"], spec["height"])
    if kind == "input.button":
        return "按鈕「%s」" % spec.get("label", "")
    return ""
