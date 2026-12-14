离线规则回放（输入 Token 为估算） · 3 例 · 2026-12-14T07:58:05.972672+00:00

| 方法 | 分类 Top-1 | 平均输入 Token | 平均步数 | 定位秒数 | 沙箱修复 | SQL 拦截 |
|---|---:|---:|---:|---:|---:|---:|
| Single-LLM Baseline | 0.0% | 343 | 1.0 | 0.00054 | N/A | 100.0% |
| Naive ReAct Baseline | 66.67% | 31612 | 1.0 | 0.01817 | N/A | 100.0% |
| OpsGraph V3 | 100.0% | 5586 | 2.67 | 0.05367 | N/A | 100.0% |

## V2 / V3 同场景对比

| 方法 | 整体 Top-1 | L3 Top-1 | 平均图内步数 | 平均输入 Token 估算 |
|---|---:|---:|---:|---:|
| OpsGraph V2 (Single-Agent) | 100.00% | 100.00% | 2.33 | 3017.7 |
| OpsGraph V3 (Multi-Agent + Topology + Storm Correlation) | 100.00% | 100.00% | 2.67 | 5585.7 |

| 专家 | 派单次数 | 占比 |
|---|---:|---:|
| telemetry_agent | 5 | 62.50% |
| data_infra_agent | 2 | 25.00% |
| code_fix_agent | 1 | 12.50% |

L3 共 1 场，每场 12 条。12 条告警归并为 1 组，noise_reduction_ratio = 91.67%。
