# EdgeWeave

[English](README.md)

EdgeWeave 讓不同的 ESP32 板子變成同一個平台：每個裝置把自己會的事登記成「能力」，全部匯進同一個能力池，App 只對能力池寫、不對某一塊板子寫。
所以同一份 App 能在不同板子、多台裝置上跑。裝置透過 [BorrowLink](https://github.com/edgeweave-labs/borrowlink) 和 Hub 連線。

- **對能力寫，不對板子寫。** 螢幕、按鈕、感測器和主機服務都只在[一份契約](deps/edgeweave-sdk/docs/capability-contract.md)裡描述一次。
- **證據來自裝置本身。** 畫面是從顯示它的裝置讀回來的，附裝置身分和檢查碼；「送出去了」不等於「顯示了」。
- **說一句話就看到結果。** [工作台](docs/guides/workbench.md)即時顯示每台裝置；[vibe 模式](docs/guides/vibe-mode.md)讓 agent 依一句話寫出 App。
- **更新不會把裝置弄壞。** App 幾秒內安裝完成、不動韌體；韌體更新走 [Molt](https://github.com/edgeweave-labs/molt)，有救援路徑。

狀態：正式發布前。平台目前已經在真的裝置（電子紙、觸控 LCD 板子）上運作，第一個正式版之前介面還可能調整。

## 30 秒上手

需要 `git`、`gcc`、`make`、Python 3 加 [Pillow](https://pypi.org/project/pillow/)；畫面上要出現中文的話還需要 CJK 字型。

```sh
git clone --recurse-submodules https://github.com/edgeweave-labs/edgeweave.git
cd edgeweave
make                    # 編譯 C 的部分（渲染器、Lua 執行器、韌體的主機版），並產生契約檔
bin/weave ui            # 在本機位址開瀏覽器工作台（Ctrl-C 結束）
```

`--recurse-submodules` 只會帶進 EdgeWeave SDK（`deps/edgeweave-sdk`）；BorrowLink、Molt 是同層的 sibling repo（`~/Projects/edgeweave-borrowlink`、`~/Projects/edgeweave-molt`），需要時另外 clone。

`bin/weave doctor` 檢查環境，`make test` 跑全部測試。所有操作都經過同一個指令 `weave`，見 [CLI 參考](docs/reference/cli.md)（英文）。

## 組成

| 部分 | 位置 | 是什麼 |
|---|---|---|
| EdgeWeave 平台 | 這個 repo | Hub、工作台、安裝與部署、vibe 模式、`weave` 指令 |
| EdgeWeave SDK | [`deps/edgeweave-sdk`](https://github.com/edgeweave-labs/edgeweave-sdk) 內的 `contract/`、`runtime/`、`firmware/node_core` | 能力契約與裝置端 runtime，給裝置和第三方引用（以 submodule 釘版） |
| BorrowLink | [`~/Projects/edgeweave-borrowlink`](https://github.com/edgeweave-labs/borrowlink)（sibling repo） | 裝置與 Hub 之間的傳輸協定 |
| Molt | [`~/Projects/edgeweave-molt`](https://github.com/edgeweave-labs/molt)（sibling repo） | 裝置的 OTA 更新與救援函式庫 |
| 外掛 | 你自己的 repo | 額外的能力種類、提供者與型號（[指南](docs/guides/write-a-plugin.md)） |
| App 工作區 | 你自己的資料夾 | 你的 App，每個 App 一個自己的 git repo（[設定](docs/reference/configuration.md)） |

架構圖見 [README.md](README.md#how-it-fits-together) 與 [docs/architecture.md](docs/architecture.md)。

## 文件

文件以英文為主，入口在 [docs/README.md](docs/README.md)。工作台與 `weave` 指令預設顯示英文，設定 `EDGEWEAVE_LANG=zh-TW`（或系統語系是繁中）就顯示繁體中文；
繁中用詞照[詞彙表](docs/reference/glossary.md)。

## 參與

見 [CONTRIBUTING.md](CONTRIBUTING.md)（英文）。安全問題的回報方式見 [SECURITY.md](SECURITY.md)。

## 授權

**公開原始碼，禁止商用。** EdgeWeave 採用 [PolyForm Noncommercial License 1.0.0](LICENSE)：個人專案、學習、研究等非商業用途可以使用、修改、分享。
商用請另洽授權：在這個 repo 開一個 issue 聯絡我們。以英文授權原文為準。

- [EdgeWeave SDK](deps/edgeweave-sdk)（`deps/edgeweave-sdk`）是另一份作品，採用 Apache License 2.0，不受上面的限制。
- 其他作者的內容保留原本的授權，見 [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt)；轉發時要一併附上的著作權聲明在 [NOTICE](NOTICE)。
