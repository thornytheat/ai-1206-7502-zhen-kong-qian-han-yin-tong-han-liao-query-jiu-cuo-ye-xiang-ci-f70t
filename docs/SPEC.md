# braze_alloy_query 规格契约 (`SPEC.md`)

## 1. 数据结构与接口契约

### 1.1 文本清洗与双偏移 (`braze_term_scanner`)
- **输入**：原始检索字符串 `raw_query: str`（允许混杂中文俗称、全角数字/字母、零宽字符 `\u200b/\u200c/\u200d/\ufeff`、Emoji 标记及组合变音符）。
- **输出**：`ScanResult` 包含 `normalized_text: str` 与 `tokens: tuple[SpanToken, ...]`。
- **不变量**：对每个 `SpanToken`，必须同时满足：
  - `raw_query[tok.char_start:tok.char_end] == tok.raw_slice`
  - `raw_query.encode("utf-8")[tok.byte_start:tok.byte_end].decode("utf-8") == tok.raw_slice`

### 1.2 成分、液相线与间隙分档 (`liquidus_comp_norm`)
- **温度精度**：使用 `decimal.Decimal` 进行华氏到摄氏转换 `C = (F - 32) * 5 / 9`，校验 `solidus_c <= liquidus_c`。
- **成分守恒**：支持 `Ag72Cu28`、`72Ag-28Cu`、`Ag 15%, Cu 80%, P 5%`、`Cu bal` 等格式，元素百分比总和容限 `[99.0, 100.05]`（单点查询允许部分元素片段）。
- **间隙分档半开区间**：
  - `tight_capillary`: `[0.01, 0.05)` mm
  - `standard_vacuum`: `[0.05, 0.13)` mm
  - `wide_bridge`: `[0.13, 0.25)` mm
  - `excessive_gap`: `[0.25, +inf)` mm

### 1.3 同义词缩环与束搜索 (`filler_syngraph`)
- 使用 Tarjan 强连通分量（SCC）将双向或循环俗称子图折叠为有向无环凝聚图（Condensed DAG），每个连通分量按确定性规则选举规范代表元。
- 束搜索长度归一化评分：
  $$\text{score}(p) = \frac{\sum_{e \in p} \log(\max(w_e, 10^{-6}))}{( |p| + 1 )^{\alpha}}, \quad \alpha = 0.7$$
- 缓存键必须绑定当前 `config_hash`，词典切换后旧缓存立即失效。

### 1.4 规则优先级仲裁 (`cadmium_ban_gate`)
- 规则按 `(-priority, rule_id)` 固定全序排序，保证决策与输入规则顺序无关：
  - `100`：`HARD_BLOCK_ROHS_CADMIUM`（`Cd > 0.01%`）
  - `95`：`HARD_BLOCK_AVIATION_CADMIUM`（航空件 `Cd > 0%`）
  - `90`：`HARD_BLOCK_VACUUM_ZINC`（真空钎焊 `Zn > 1.0%`）
  - `80`：`HARD_BLOCK_PHOSPHIDE_FERROUS`（钢/镍基/钛基材 `P > 0.5%`）
  - `60`：`CONDITIONAL_CLEARANCE_OUT_OF_RANGE`
- 当低优先级规则与高优先级阻断同时命中时，输出主裁决 `BLOCK`、阻断凭证编号及完整 `RuleConflictRecord` 列表。

### 1.5 数值稳定校准与 OOD 拒识 (`alloy_score_cal`)
- 平移 LogSumExp：
  $$\text{LSE}(z) = m + \log \sum_i \exp(z_i - m), \quad m = \max_i z_i$$
  相对 50 位 `Decimal` 高精度参考实现误差容限 `atol < 1e-6`（支持 `±500` 极端 Logits）。
- 温度缩放概率：$p_i = \text{softmax}(z / T)_i$，$T > 0$ 通过最小化负对数似然（NLL）拟合以降低期望校准误差（ECE）。
- Helmholtz 自由能分布外（OOD）判别：
  $$E(z; T) = -T \cdot \text{LSE}(z / T)$$
  当 $E(z; T) > \tau_{\text{ood}}$ 时触发 `OOD_FREE_ENERGY_EXCEEDED` 拒识。

### 1.6 灰度词典台账与哈希链审计 (`braze_edition_hub` / `filler_audit_journal`)
- SQLite WAL + `BEGIN IMMEDIATE` + `WHERE active_version = expected_version` 乐观锁；过期版本提交返回 `STALE_VERSION_CONFLICT`。
- 灰度路由：`int(sha256(salt + ":" + operator_id)[:8], 16) % 100 < canary_percent`。
- 审计链：`entry_hash = sha256(canonical_json(seq_no, prev_hash, config_hash, query_digest, decision_digest))`。
- 原子 JSON 导出：同目录临时文件写入 -> `flush()` -> `os.fsync()` -> `os.replace()`。

### 1.7 离线检索评测 (`braze_bench_eval`)
- 输出 `MRR`、`NDCG@k`、`Recall@k` 与分桶诊断状态码：
  - `OK`
  - `EMPTY_RELEVANT_SET`
  - `EMPTY_PREDICTIONS`
  - `ALL_NEGATIVE_BUCKET`

## 2. 诊断原因码清单

- `OK` / `VACUUM_QUALIFIED_FILLER` / `COPPER_PHOSPHORUS_QUALIFIED`
- `ROHS_CADMIUM_EXCEEDED` / `AVIATION_CADMIUM_ZERO_TOLERANCE` / `VACUUM_ZINC_VOLATILIZATION_RISK` / `BRITTLE_PHOSPHIDE_INTERFACE`
- `CLEARANCE_MISMATCH` / `OOD_FREE_ENERGY_EXCEEDED`
- `STALE_VERSION_CONFLICT` / `DB_FALLBACK_MEMORY` / `EXPORT_PATH_UNWRITABLE`
- `EMPTY_RELEVANT_SET` / `EMPTY_PREDICTIONS` / `ALL_NEGATIVE_BUCKET`
