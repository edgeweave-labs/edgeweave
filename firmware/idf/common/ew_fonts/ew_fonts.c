/* 韌體內嵌的備用字型：見 ew_fonts.h。字型檔由 CMake 在建置時用 tools/ewfont.py 產生並嵌入。 */
#include "ew_fonts.h"

extern const uint8_t ew_text16_start[] asm("_binary_ew_text16_ewf_start");
extern const uint8_t ew_text16_end[] asm("_binary_ew_text16_ewf_end");
extern const uint8_t ew_text28_start[] asm("_binary_ew_text28_ewf_start");
extern const uint8_t ew_text28_end[] asm("_binary_ew_text28_ewf_end");
extern const uint8_t ew_digits96_start[] asm("_binary_ew_digits96_ewf_start");
extern const uint8_t ew_digits96_end[] asm("_binary_ew_digits96_ewf_end");

static ew_font s_text16, s_text28, s_digits96;
static const ew_font *s_text_ptrs[2];
static ew_font_set s_text_set = {s_text_ptrs, 0};
static ew_font_source s_source;
static int s_inited;
static int s_digits_ok;
static int s_rc;

int ew_fonts_init(void)
{
    if (s_inited) {
        return s_rc;
    }
    s_inited = 1;
    s_rc = EW_FONT_OK;
    const int r16 = ew_font_open(&s_text16, ew_text16_start, (size_t)(ew_text16_end - ew_text16_start));
    const int r28 = ew_font_open(&s_text28, ew_text28_start, (size_t)(ew_text28_end - ew_text28_start));
    const int r96 = ew_font_open(&s_digits96, ew_digits96_start, (size_t)(ew_digits96_end - ew_digits96_start));
    unsigned n = 0;
    if (r16 == EW_FONT_OK) {
        s_text_ptrs[n++] = &s_text16;
    }
    if (r28 == EW_FONT_OK) {
        s_text_ptrs[n++] = &s_text28;
    }
    s_text_set.n = n;
    s_digits_ok = r96 == EW_FONT_OK;
    s_rc = r16 != EW_FONT_OK ? r16 : (r28 != EW_FONT_OK ? r28 : r96);
    s_source.name = "builtin";
    s_source.get = ew_font_set_get;
    s_source.ctx = &s_text_set;
    return s_rc;
}

const ew_font_set *ew_fonts_text(void)
{
    ew_fonts_init();
    return &s_text_set;
}

const ew_font *ew_fonts_digits(void)
{
    ew_fonts_init();
    return s_digits_ok ? &s_digits96 : NULL;
}

const ew_font_source *ew_fonts_builtin_source(void)
{
    ew_fonts_init();
    return &s_source;
}
