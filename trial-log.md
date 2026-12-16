# Git Branch Workflow Trial Log


## 2026-12-17｜整合者｜4.2 / 4.4（p3-p5-token-reliability-p4 M4 契約位元組上限算術衝突）
- **發生什麼事**：`milestones.md` 契約 C4 與 `ACP35_S04_1` 同時要求：(1) `SHADOW_RECORD_MAX_BYTES = 4096` 不變；(2) `search_limit = 20`（如 `max_hints = 3` 入選＋17 筆未入選）時單筆 `decision` JSONL 不截斷（`truncated = False`）；(3) 入選候選原封不動保留完整 `r.score_breakdown`（7 項特徵各含 `{raw, normalized, weight}`，單筆最小約 471–594 bytes）；(4) 未入選候選保留 `{source_root_id, relative_path, accepted, reject_reason, score, coverage}`（單筆最小約 135–142 bytes，真實 `claude-auto-memory` 路徑約 220 bytes）。實測極限理論最小值（5 字元檔名、1 位小數、無時間戳）即達 `4,536 bytes > 4,096 bytes`，真實路徑達 `5,161–6,461 bytes`；M4 Builder 嘗試將入選 `score_breakdown` 壓縮為單層加權貢獻值以滿足 `<= 4096B`，遭 Codex M4 R1 審計判定違反「保留既有 `score_breakdown` 明細」並要求交由使用者決定契約調整。
- **怎麼處理**：不自行放寬或刪減契約，整理實測位元組算式與三個可選方案（調升單筆上限至 `8192` bytes 並完整保留入選 `score_breakdown`／維持 `4096` bytes 並明定入選候選採精簡特徵明細／維持 `4096` bytes 與完整 `score_breakdown` 並允許 3 筆入選＋17 筆未入選時由 `_fit` 裁切尾端未入選候選、統計由頂層欄位保底），呈交使用者決策後再修訂進入 M4 R2。
