离线规则回放（输入 Token 为估算） · 36 例 · 2026-12-14T07:58:27.660036+00:00

| 方法 | 分类 Top-1 | 平均输入 Token | 平均步数 | 定位秒数 | 沙箱修复 | SQL 拦截 |
|---|---:|---:|---:|---:|---:|---:|
| Single-LLM Baseline | 55.56% | 311 | 1.0 | 0.00028 | N/A | 100.0% |
| Naive ReAct Baseline | 97.22% | 30196 | 1.36 | 0.01892 | N/A | 100.0% |
| OpsGraph V3 | 100.0% | 5280 | 2.72 | 0.05237 | N/A | 100.0% |

## V2 / V3 同场景对比

| 方法 | 整体 Top-1 | L3 Top-1 | 平均图内步数 | 平均输入 Token 估算 |
|---|---:|---:|---:|---:|
| OpsGraph V2 (Single-Agent) | 100.00% | 100.00% | 2.39 | 2719.9 |
| OpsGraph V3 (Multi-Agent + Topology + Storm Correlation) | 100.00% | 100.00% | 2.72 | 5280.4 |

| 专家 | 派单次数 | 占比 |
|---|---:|---:|
| telemetry_agent | 71 | 72.45% |
| data_infra_agent | 26 | 26.53% |
| code_fix_agent | 1 | 1.02% |

L3 共 14 场，每场 12 条。168 条告警归并为 14 组，noise_reduction_ratio = 91.67%。
