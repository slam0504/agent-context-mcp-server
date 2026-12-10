# 合成評估語料與案例（`eval/synthetic/`）

本目錄提供可提交至版本控制、不含任何本機路徑或真實記憶內容的合成評估集：

- `corpus/`：合成 Markdown 語料（保留原有 8 份邊界／分塊／日期／平手測試檔，並新增涵蓋 `active` / `superseded` / `deprecated` / `【已失效】` / `manual-only` 的文件）。
- `cases.yaml`：符合 `eval/schema/cases.schema.md` draft 格式的合成評估案例，涵蓋 `calibration` 與 `holdout` 兩個分區、`manual` 與 `auto` 兩種模式、正例與負例（每分區至少 10 個 `auto` 負例）及 current／superseded `rank_constraints`。

使用 `agent_context.evalkit.synthetic.build_synthetic_env(root)` 可將本目錄語料與 repo `config/` 複製至隔離暫存目錄 `root`，建立 `auto_hint.mode: "off"` 的 `sources.local.yaml` 並重建索引，產出解析好隔離路徑的 `cases.yaml` 以供 `freeze_dataset` 與 `run_eval` 驗證流程使用。

> 合成案例通過 spec 8.6 門檻僅代表離線評估與門檻判定機制運作正常，不代表真實語料已達開啟 `auto_hint` 的門檻。
