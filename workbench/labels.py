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


def rule_tr(code):
    key = "rule.%s" % code
    return Tr(key) if key in i18n.catalog(i18n.DEFAULT) else str(code)


def reject_tr(index0, code):
    """「第 N 個元素 …原因」：index0 是渲染器給的從 0 起算的編號。"""
    return Tr("tl.reject", n=index0 + 1, rule=rule_tr(code))


def element_tr(kind):
    key = "elem.%s" % kind
    return Tr(key) if key in i18n.catalog(i18n.DEFAULT) else str(kind)
