#pragma once
// 按鍵：BOOT（GPIO0，低電位有效，標準 strapping 腳）。
// B 段要在真機確認這顆鍵存在且是 GPIO0：開機按住 1.5 秒要進安全模式，深睡中按下要能喚醒。
// 如果板子根本沒有 BOOT 鍵或腳位不對，B 段把這裡換掉（不要硬湊）。
namespace board {

void buttons_init();
bool boot_pressed();

}  // namespace board
