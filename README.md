# EdgeWeave

讓不同的 ESP32 板子變成同一個平台：每個裝置把自己會的事登記成「能力」，匯進一個能力池；功能（app）只對能力池寫，所以同一份 app 能在不同板子、多台裝置和模擬器上跑。裝置之間用 [BorrowLink](https://github.com/edgeweave-labs/borrowlink) 共享數據、接口和網路。

- 設計與階段：[DESIGN.md](DESIGN.md)
- 目前要做的：[SPEC-P1.md](SPEC-P1.md)（不需要硬體的最小閉環）
- 能力定義（唯一的一份）：[contract/capabilities.toml](contract/capabilities.toml)
- 範例 app：[examples/](examples/README.md)（自己的 app 放工作區，每個 app 自己一個 git repo，不放這個 repo）
- 外掛（自己的能力、提供者、板子另放一個 repo；外掛不帶 app）：[docs/plugins.md](docs/plugins.md)
- 設定檔 `edgeweave.toml`（外掛、工作區、secrets 的位置；`weave config`）：[docs/configuration.md](docs/configuration.md)
- 給 agent 的規則：[AGENTS.md](AGENTS.md)；寫 app 的技能：[.agents/skills/](.agents/skills/README.md)
- 連線層提案稿（Stream binding、對 BorrowLink 的疑問）：[docs/stream-binding.md](docs/stream-binding.md)

狀態：2026-11-15 開專案；P1（不需要硬體的最小閉環）已實作並通過 `make test`。

```
git submodule update --init
make test        # 全部測試（建置＋單元＋端到端）
bin/weave demo   # 兩塊假板子＋主機服務＋示範 app，輸出 out/epaper.png、out/c6.png、out/trace.jsonl
bin/weave doctor # 檢查環境
```
