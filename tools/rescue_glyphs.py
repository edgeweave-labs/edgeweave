#!/usr/bin/python3
"""救援映像畫面上的「救援模式」四個字：預先點陣化成一小段內嵌位元（救援映像不帶整份字型）。

字型：Noto Sans CJK TC Bold（SIL Open Font License 1.1，和 Hub 的 raster.text 第一順位同一款）。4 個字、每個 96×96、並排成 384×96 的
1 bpp 遮罩（MSB 在左、每列補齊到整個位元組、1＝墨），寫成 firmware/idf/metalio/main/rescue_glyphs.h 進 git（建置時不需要 Pillow 或字型）。
改字或字級才需要重跑：

    /usr/bin/python3 tools/rescue_glyphs.py            # 重新產生
    /usr/bin/python3 tools/rescue_glyphs.py --check    # 檢查 repo 裡的檔案和重新產生的相同（沒有字型就略過）
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "firmware" / "idf" / "metalio" / "main" / "rescue_glyphs.h"
TEXT = "救援模式"
PX = 96
FAMILY = "Noto Sans CJK TC"
FONT_CANDIDATES = [
    "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]


class FontError(Exception):
    pass


def find_font(path=None):
    from PIL import ImageFont
    for p in ([path] if path else FONT_CANDIDATES):
        if not Path(p).exists():
            continue
        for i in range(16):
            try:
                f = ImageFont.truetype(p, PX, index=i)
            except OSError:
                break
            if f.getname() == (FAMILY, "Bold"):
                return p, f
    raise FontError("找不到 %s Bold（Fedora：dnf install google-noto-sans-cjk-fonts；或用 --font 指定）" % FAMILY)


def render_title(font):
    """TEXT 的每個字畫在 PX×PX 的格子正中央，並排成一張 (PX*字數)×PX 的 1 bpp 遮罩。回傳 (寬, 高, 位元組)。"""
    from PIL import Image, ImageDraw
    w, h = PX * len(TEXT), PX
    img = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(img)
    for i, ch in enumerate(TEXT):
        d.text((i * PX + PX / 2, PX / 2), ch, font=font, fill=255, anchor="mm")
    stride = (w + 7) // 8
    out = bytearray(stride * h)
    pix = img.load()
    for y in range(h):
        for x in range(w):
            if pix[x, y] >= 128:
                out[y * stride + x // 8] |= 0x80 >> (x % 8)
    return w, h, bytes(out)


def generate(font_path=None):
    used, font = find_font(font_path)
    w, h, bits = render_title(font)
    lines = [
        "/* 由 tools/rescue_glyphs.py 產生，不要手改。「%s」%d 個字、每個 %d×%d px，並排成 %d×%d 的 1 bpp 遮罩" % (TEXT, len(TEXT), PX, PX, w, h),
        " * （MSB 在左、每列補齊到整個位元組、1＝墨）。字型：%s Bold（SIL Open Font License 1.1）。" % FAMILY,
        " * 救援映像不帶整份字型，所以這幾個字預先點陣化。 */",
        "#ifndef RESCUE_GLYPHS_H",
        "#define RESCUE_GLYPHS_H",
        "",
        "#include <stdint.h>",
        "",
        "#define RESCUE_TITLE_W %d" % w,
        "#define RESCUE_TITLE_H %d" % h,
        "",
        "static const uint8_t rescue_title_bits[%d] = {" % len(bits),
    ]
    for i in range(0, len(bits), 24):
        lines.append("    " + ",".join("0x%02x" % b for b in bits[i:i + 24]) + ",")
    lines += ["};", "", "#endif", ""]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--font", default=None, help="字型檔（.ttc；預設找 Noto Sans CJK TC Bold）")
    ap.add_argument("--check", action="store_true", help="只檢查 repo 裡的 rescue_glyphs.h 和重新產生的相同")
    a = ap.parse_args(argv)
    try:
        text = generate(a.font)
    except FontError as e:
        print("錯誤：%s" % e, file=sys.stderr)
        return 3 if a.check else 1
    if a.check:
        ok = OUT.exists() and OUT.read_text() == text
        print("rescue_glyphs.h %s" % ("和字型產生的相同" if ok else "和字型產生的不同（重跑 tools/rescue_glyphs.py）"))
        return 0 if ok else 1
    OUT.write_text(text)
    print("寫了 %s（%d bytes）" % (OUT, len(text)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
