# 核准紀錄：agent-neutral-installer v2

- 版本：v2
- 前一版：v1
- 前一版雜湊：574dd248ebd09b4de5d2711529eb468d2aa7bd42
- 規格路徑：docs/acceptance/agent-neutral-installer.md
- 規格 commit：20ecc33a0bdfa52e2108d0f186a98953ae3ec762
- 規格雜湊：bae1b52696b7c8be92ad3451743eed498d2c1195
- 核准日期：2026-12-13
- 使用者原話：「核准 BDD 驗收規格 v2（commit 20ecc33），接受 ACINS_S01_1 至 ACINS_S07_1 採延後驗證豁免跨 squash 紅燈 Phase trailer 追溯（仍須實跑 19/19 案例全數通過）。」
- 核准範圍：新增 0、修改 0、移除 0、未變 19；區段變動：無（僅於接受的例外新增 19 案延後驗證，豁免 ac_trace.py:1304 未載於 skill 文件之跨 squash 紅燈 Phase trailer 追溯，仍強制實跑全部 19 個自動化測試並保留 workflow-records 內既有 red-p1.md 至 red-p9.md）

## 接受的例外

| 案例 ID | 例外種類 | 剩餘風險 |
|---|---|---|
| ACINS_S01_1 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p1.md（commit 27760be）；自動化測試仍強制實跑 |
| ACINS_S01_2 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p1.md（commit 27760be）；自動化測試仍強制實跑 |
| ACINS_S01_3 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p1.md（commit 27760be）；自動化測試仍強制實跑 |
| ACINS_S02_1 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p2.md（commit 7847c84）；自動化測試仍強制實跑 |
| ACINS_S02_2 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p2.md（commit 7847c84）；自動化測試仍強制實跑 |
| ACINS_S02_3 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p2.md（commit 7847c84）；自動化測試仍強制實跑 |
| ACINS_S02_4 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p3.md（commit cb92ebd）；自動化測試仍強制實跑 |
| ACINS_S03_1 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p4.md（commit bcb0e21）；自動化測試仍強制實跑 |
| ACINS_S03_2 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p4.md（commit bcb0e21）；自動化測試仍強制實跑 |
| ACINS_S04_1 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p7.md（commit 90d8e9f）；自動化測試仍強制實跑 |
| ACINS_S04_2 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p7.md（commit 90d8e9f）；自動化測試仍強制實跑 |
| ACINS_S04_3 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p7.md（commit 90d8e9f）；自動化測試仍強制實跑 |
| ACINS_S05_1 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p6.md（commit b8ae1ca）；自動化測試仍強制實跑 |
| ACINS_S05_2 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p6.md（commit b8ae1ca）；自動化測試仍強制實跑 |
| ACINS_S05_3 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p6.md（commit b8ae1ca）；自動化測試仍強制實跑 |
| ACINS_S06_1 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p8.md（commit b94efdd）；自動化測試仍強制實跑 |
| ACINS_S06_2 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p8.md（commit b94efdd）；自動化測試仍強制實跑 |
| ACINS_S06_3 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p8.md（commit b94efdd）；自動化測試仍強制實跑 |
| ACINS_S07_1 | 延後驗證 | ac_trace.py:1304 要求階段分支紅燈 commit 帶 Phase trailer（未載於 skill 文件），跨 squash 紅燈鏈改由人工查閱 workflow-records/red-p9.md（commit bdfa612）；自動化測試仍強制實跑 |

## 本版差異

- 摘要：新增 0、修改 0、移除 0、未變 19；區段變動：無

| 異動 | 項目 | 說明 | 來源 |
|---|---|---|---|

## 指紋表

| 項目 | 指紋 | 狀態 | 核准於 |
|---|---|---|---|
| ACINS_S01_1 | 99feeb4f119dc28419b552dba5660192c12cbfadc7617c57cc19e5153378e192 | 有效 | v1 |
| ACINS_S01_2 | cbd70b4c963e3ad11c67fa76a3f6c0847fc66f5e189d3f33d196e4b1933ce913 | 有效 | v1 |
| ACINS_S01_3 | dfa0b53533aa947192a150d583977bb5be9f30675374077ad1c688b19376ec7d | 有效 | v1 |
| ACINS_S02_1 | ca93ec181719f8d4575962540e762c514648a00463586d32d9e8798586ce13a9 | 有效 | v1 |
| ACINS_S02_2 | 898e8ec11c4b42fbd396ab5a5048e7162e5d94edb9cdfc35fed4675b32c8aa99 | 有效 | v1 |
| ACINS_S02_3 | 7862e6f3a26ae90050f817cd2b8112c4c5beea67363b5868d4d9e0792163f999 | 有效 | v1 |
| ACINS_S02_4 | 5c8671f0d7c83b0f7cf01a409926578fc7da3c2a8fb1614649d37d1a2d994851 | 有效 | v1 |
| ACINS_S03_1 | 28d477e82a370895647d33217888d583ccf09737781ecab9cb9f069bdbd837f0 | 有效 | v1 |
| ACINS_S03_2 | 06da6f990d89f0a599f0e02482ed62f159e0c06be8e1c94e83ba6049ec4606bf | 有效 | v1 |
| ACINS_S04_1 | 6df7917b4109c7a1a61e11d05f3d04f21a1a66345ab40e414ec8241a08155de5 | 有效 | v1 |
| ACINS_S04_2 | cd919c5a2c5f79b72ce5098f2d24c7577612baa4b9c572e250f58daf75b95ec2 | 有效 | v1 |
| ACINS_S04_3 | 553b125a707c4af163cc5a5a71bcd4bfdf1e8f5e8efce91ea1aff98d97262a93 | 有效 | v1 |
| ACINS_S05_1 | 64406cf9defc29bbc76cce46b5cc682ef70b0cf56d12fb1fecdcc3fd460838d7 | 有效 | v1 |
| ACINS_S05_2 | 01cfc964e893905af182c141f204340bbc11f4ee5863f6486f531473522f8155 | 有效 | v1 |
| ACINS_S05_3 | 55c7657434dcad260900f56f922f2b52bb056f62c84b73bb8c50cd7b73ae5ff9 | 有效 | v1 |
| ACINS_S06_1 | e0421b650fc121aef03026789cc8fad531ef8b598b02097d059b5bd1d7821fcb | 有效 | v1 |
| ACINS_S06_2 | 3f9a60f4b42732edb2d7e3b26ba3dc379e9ecc9ef079721cbed2b882ba9f299d | 有效 | v1 |
| ACINS_S06_3 | 60512416e8b02758eb5b8c007485544ec10fadf2cedb93314e4037e0890e0283 | 有效 | v1 |
| ACINS_S07_1 | 6041b7803f4f8ee086476506cc2b5021702c554ffd92b4646aebcd4d0bfedce3 | 有效 | v1 |
| 區段：開頭 | 39d6fb793ae6fc240831f426fde2f66120d441997c1f3af8bb8980046dda0933 | 有效 | v1 |
| 區段：案例展開檢查清單 | 7e0c916c411c18c6b28de5ac129143dec09dfab3ee0f4a3181ea4ee7a9bc5070 | 有效 | v1 |
| 區段：人工例外申請 | ee5a7cd22f00fc36baa7315e1f84824c87342c8698b20e1d7b9b4d66ae417014 | 有效 | v1 |
| 區段：索取清單 | 08d703314c0213e6ed881f4e041c9612ac8e16ceefea3f1a8309b5625e8c901a | 有效 | v1 |
