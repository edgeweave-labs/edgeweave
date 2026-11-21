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

// 觸控晶片（AXS15231B）回報的原始座標 → 場景座標。2026-11-21 真機的 Hub trace：31 次觸控全是 y＝171、x 只有 587／610，
// 也就是原始 x 一直超過 171（被當面板欄夾進去）：晶片的 x 沿 640 的長邊、y 沿 172 的短邊，和驅動預設的「x＝面板欄、y＝面板列」是反的，
// 所以交換：面板欄＝原始 y、面板列＝原始 x（方向 0：sx＝639－原始 x、sy＝原始 y）。
// 交換已有證據；每個軸有沒有再鏡射還沒在真機證實，要靠 board_touch.cpp 的「contact raw」log 四角點一遍確認，再改這一個函式、更新 tests/test_battery_mode.py 的釘住測試。
template <int Rotation>
constexpr void scene_from_touch_raw(int raw_x, int raw_y, int *x, int *y) {
  scene_from_panel<Rotation>(raw_y, raw_x, x, y);
}

}  // namespace board
