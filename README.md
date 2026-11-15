# EdgeWeave

讓不同的 ESP32 板子變成同一個平台：每個裝置把自己會的事登記成「能力」，匯進一個能力池；功能（app）只對能力池寫，所以同一份 app 能在不同板子、多台裝置和模擬器上跑。裝置之間用 [BorrowLink](https://github.com/edgeweave-labs/borrowlink) 共享數據、接口和網路。

- 設計與階段：[DESIGN.md](DESIGN.md)
- 目前要做的：[SPEC-P1.md](SPEC-P1.md)（不需要硬體的最小閉環）
- 能力定義（唯一的一份）：[contract/capabilities.toml](contract/capabilities.toml)
- 給 agent 的規則：[AGENTS.md](AGENTS.md)

狀態：2026-11-15 開專案，P1 尚未實作。

```
git submodule update --init
make test        # P1 完成後
bin/weave demo   # P1 完成後：兩塊假板子＋示範 app，輸出 out/*.png
```
