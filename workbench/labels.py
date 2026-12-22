"""白話名稱：能力種類、錯誤規則、元素種類。只管「怎麼說」，規則本身仍以契約和渲染器為準；字都在語系檔（i18n/<語言>/srv.json 的 kind.*／rule.*／elem.*），
這裡只給「字的代碼」（i18n.Tr），由知道語言的那一端翻成字。沒有登記的種類用契約的 label，再沒有就原樣顯示 kind，不會壞。"""
import i18n
from i18n import Tr

KIND_ORDER = ["display.scene", "display.backlight", "input.button", "input.touch", "sense.temperature", "sense.humidity",
              "sense.battery", "actuator.led", "audio.tone", "raster.text", "ai.llm", "net.http", "photo.library", "host.actions", "sim.control"]

SENSORS = ("sense.temperature", "sense.humidity", "sense.battery")


def kind_tr(kind):
    """能力種類的名字（Tr 或字串）。"""
    key = "kind.%s" % kind
    if key in i18n.catalog(i18n.DEFAULT):
        return Tr(key)
    try:
        import contract
        return contract.load()["capabilities"].get(kind, {}).get("label") or str(kind)      # 外掛的能力在 contract.toml 自己寫 label
    except Exception:  # noqa: BLE001
        return str(kind)


def kind_text(kind, lang=None):
    return i18n.text(kind_tr(kind), lang)


PALETTE_LISTED = 8          # a palette up to this long is written out in the sentence


def color_tr(name):
    key = "color.%s" % name
    return Tr(key) if key in i18n.catalog(i18n.DEFAULT) else str(name)


def rule_tr(code, color=None, palette=None):
    """Why an element is refused. `color` (the one that was asked for) and `palette` (what the screen has) make the two colour rules say which colour it is."""
    key = "rule.%s" % code
    if code in ("unknown_color", "bad_background") and isinstance(color, str) and palette:
        listed = [color_tr(c) for c in palette] if len(palette) <= PALETTE_LISTED else None
        return Tr(key + (".is_only" if listed else ".is"), color=color_tr(color), **({"palette": listed} if listed else {}))
    return Tr(key) if key in i18n.catalog(i18n.DEFAULT) else str(code)


def rule_of(code, scene, spec, index0):
    """The same, with the colour taken from the refused scene."""
    els = scene.get("elements") or []
    asked = scene.get("background") if code == "bad_background" else (els[index0].get("color") if 0 <= index0 < len(els) else None)
    return rule_tr(code, asked, spec.get("palette"))


def reject_tr(index0, code, scene=None, spec=None):
    """「第 N 個元素 …原因」：index0 是渲染器給的從 0 起算的編號。scene and spec, when they are known, let the sentence name the colour."""
    return Tr("tl.reject", n=index0 + 1, rule=rule_of(code, scene, spec, index0) if scene and spec else rule_tr(code))


def element_tr(kind):
    key = "elem.%s" % kind
    return Tr(key) if key in i18n.catalog(i18n.DEFAULT) else str(kind)
