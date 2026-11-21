#pragma once
// 場景（640×172，橫的）↔ 面板原生（172×640，直的）的座標換算：顯示和觸控共用這一份，只有這裡定義旋轉。
// 沒有任何 IDF 依賴，主機上用 g++ 就能編（tests/test_touch_rotation.py 對每個像素驗證來回一致）。
//
// 方向 0：panel(col,row) = scene(W-1-row, col)；方向 1：panel(col,row) = scene(row, H-1-col)。
// 顯示用 panel_to_scene（畫面每個面板像素取哪個場景像素），觸控用 scene_from_panel（面板座標 → app 看到的場景座標），
// 兩個是同一個對應的正反方向，所以點到的鍵一定就是畫在那個位置的鍵。
namespace board {

inline constexpr int kRotSceneW = 640;
inline constexpr int kRotSceneH = 172;

// 面板像素 (col 0..171, row 0..639) 顯示的是哪個場景像素。
template <int Rotation>
constexpr void panel_to_scene(int col, int row, int *sx, int *sy) {
  if (Rotation == 0) {
    *sx = kRotSceneW - 1 - row;
    *sy = col;
  } else {
    *sx = row;
    *sy = kRotSceneH - 1 - col;
  }
}

// 面板原生座標（觸控讀到的 col／row）→ 場景座標。超出範圍的先夾進面板範圍（觸控邊緣偶爾讀到略大的值）。
template <int Rotation>
constexpr void scene_from_panel(int col, int row, int *x, int *y) {
  if (col < 0) col = 0;
  if (col > kRotSceneH - 1) col = kRotSceneH - 1;
  if (row < 0) row = 0;
  if (row > kRotSceneW - 1) row = kRotSceneW - 1;
  panel_to_scene<Rotation>(col, row, x, y);
}

// 觸控晶片（AXS15231B）的原始座標 → 螢幕座標不在這裡：從 v0.1.10 起由 node_core 的觸控校準做（firmware/node_core/touch_cal.h，
// 旗標存在 NVS，app 的 SET → TOUCH 校準畫面設定）；板子層（board_touch.cpp）只回報晶片的原始座標。
// 預設旗標（swap＝false、flip_x＝true、flip_y＝false）就是 v0.1.9 的 scene_from_touch_raw<0>：sx＝639－原始 x、sy＝原始 y（tests/test_touch_calibration.py 釘住）。

}  // namespace board
