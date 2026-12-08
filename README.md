> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 真空钎焊银铜焊料查询纠错与液相词典灰度服务 (`braze_alloy_query`)

面向航空热表工艺员的纯 Python 3.11 标准库后端引擎，用于解析含俗称、全角符号、成分简写与混合温标的钎料检索词，完成银铜磷 / 银铜共晶 / 活性银铜钛钎料等价改写、含镉与真空高锌禁限错代仲裁、置信度校准与自由能分布外拒识、液相词典灰度发布/回滚及 SHA-256 哈希链审计导出。

## 目录结构

- `src/braze_alloy_query/braze_term_scanner/`: 脏词清洗、NFKC 归一化、全角/零宽字符剥离与字符/UTF-8 字节双偏移追踪
- `src/braze_alloy_query/liquidus_comp_norm/`: 固相线/液相线摄氏-华氏精确换算、Ag-Cu-Zn-P-Sn-Cd 成分解析与半开钎焊间隙分档
- `src/braze_alloy_query/filler_syngraph/`: 同义词图 Tarjan 强连通分量缩环、长度归一化束搜索改写与 `config_hash` 缓存
- `src/braze_alloy_query/cadmium_ban_gate/`: 含镉禁限、真空挥发锌及磷脆硬性规则优先级仲裁与冲突报告
- `src/braze_alloy_query/alloy_score_cal/`: 平移 LogSumExp/Softmax 极值稳健计算、温度缩放校准与 Helmholtz 自由能 OOD 拒识
- `src/braze_alloy_query/braze_edition_hub/`: SQLite WAL `BEGIN IMMEDIATE` 乐观锁版本台账、灰度分流及跨模块缓存失效
- `src/braze_alloy_query/filler_audit_journal/`: SHA-256 哈希链决策凭证账本与临时文件 `fsync` + `os.replace` 原子 JSON 导出
- `src/braze_alloy_query/braze_bench_eval/`: MRR、NDCG@k、Recall@k 及空相关集/空预测/全负分桶安全评测

## 快速运行

```bash
# 运行完整单元测试（Python 3.11 纯标准库）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# CLI 演示、退化边界与子命令
PYTHONPATH=src python3 -m braze_alloy_query.cli demo
PYTHONPATH=src python3 -m braze_alloy_query.cli degraded
PYTHONPATH=src python3 -m braze_alloy_query.cli scan --query "银铜磷15(HL204) 643-802℃" --base-metal copper --no-vacuum
PYTHONPATH=src python3 -m braze_alloy_query.cli rollout --action status
PYTHONPATH=src python3 -m braze_alloy_query.cli benchmark --input sample_data/canary_eval_benchmark.json --k 5

# 启动标准库 HTTP 服务（默认 0.0.0.0:8000，Compose 映射至 20002）
PYTHONPATH=src python3 -m braze_alloy_query.server
```

## HTTP 接口清单

- `GET /healthz`: 服务健康状态、当前词典版本与存储降级标志
- `GET /routes`: 可用 HTTP 路由列表
- `POST /api/query/resolve`: 钎料检索词纠错、成分对齐、合规仲裁与审计凭证生成
- `GET /api/rollout/status`: 查询当前稳定版/灰度版词典与灰度比例
- `POST /api/rollout/publish`: 提交词典灰度或全量版本（需提供 `expected_version` 乐观锁）
- `POST /api/rollout/rollback`: 回滚至历史版本并触发下游缓存失效
- `GET /api/journal/verify`: 校验 SHA-256 决策审计链完整性
- `POST /api/benchmark/eval`: 执行离线检索相关性评测
