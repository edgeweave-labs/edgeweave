// 三顆按鍵 KEY0..2（GPIO 3／4／5，上拉、按下為低）與 BOOT（GPIO0，只用來進安全模式）。
// 左右語意還沒在實機確認（Zephyr 與 Seeed wiki 的說法相反），所以事件只帶 0／1／2 的中性編號。
#pragma once

#include <cstdint>

namespace board {

constexpr int kKeyCount = 3;

void keys_init();

// 取樣一次（呼叫端大約每 10–20 ms 呼叫一次）。有事件就回 true，key＝0..2、code＝1 down、2 up、3 click、4 long。
bool keys_poll(int *key, int *code);

// 深睡前呼叫：保持上拉，並回傳 ext1 要用的腳位遮罩（KEY0..2，任一個變低就喚醒）。
uint64_t keys_arm_wake();

// 這次是哪一顆鍵把板子叫醒的（0..2）；不是按鍵喚醒或看不出來回 -1。要在 keys_init 之後、第一次 keys_poll 之前呼叫。
int keys_wake_index();

bool boot_pressed();

}  // namespace board
