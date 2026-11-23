/* 韌體內嵌的備用字型（離線中文）：16／28 px 標準字集與 96 px 數字，編進映像（flash 唯讀區，不佔 RAM）。
 * 取得字型前要先呼叫 ew_fonts_init()（開機時做一次；重複呼叫沒有副作用）。 */
#ifndef EW_FONTS_H
#define EW_FONTS_H

#include "ew_font.h"

#ifdef __cplusplus
extern "C" {
#endif

/* 驗三個內嵌字型檔；回 0＝全部可用，否則是第一個壞掉的字型的 EW_FONT_E_*（壞的那個之後會回 NULL，不影響其他）。 */
int ew_fonts_init(void);

/* 內文與標題字型（16、28 px）；依 px 取最接近的。 */
const ew_font_set *ew_fonts_text(void);
/* 數字字型（96 px，只有 0-9 : / . % - 與空白）。 */
const ew_font *ew_fonts_digits(void);
/* 韌體內嵌這個來源（給 ew_font_lookup 用；SD 卡來源之後再加在它前面）。 */
const ew_font_source *ew_fonts_builtin_source(void);

#ifdef __cplusplus
}
#endif

#endif
