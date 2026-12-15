# 注入验证中的 CPU 限流读数

[注入验证](../scripts/validate_injection.py)和[告警批处理](../scripts/alert_batch.py)为新采集记录写入 `throttling_revision=2`。这组数据供实验人员核实故障是否产生预期现象。它不改变 Agent 可查询的工具、v4 提示、告警判定或已有评分。

读数分为 `throttling`（按部署）和 `throttling_by_container`（按部署及容器名）。后者可分开看主容器与边车。两个视图分别采集，窗口边界可能稍有不同。部署名沿用实验环境的 Pod 命名约定，去掉末尾两段副本后缀。它不查询 ownerReferences，不能直接用于推断任意工作负载的归属。

## 读数怎么算

先按相同节点、Pod 和计数器序列配对，再做差。解析器保留容器名、cgroup id、CPU 等序列标识用于核对。即使 Pod 同名、计数器变大，只要两次的容器身份不同，就不能把差值归给原容器。采集摘要不输出节点名、cgroup 路径或代理错误正文。

- `cpu_m` 合计所有副本的 CPU 使用速率，单位为毫核。每条序列用 CPU 秒增量除以自身的采样间隔秒数，再乘 1000。两次时间戳必须存在且严格递增，脚本等待时长不能证明指标已刷新。
- `throttled` 保留“受限周期增量 / 全部周期增量”的字符串。每条序列的两个周期计数器必须来自同一身份和时间窗。核对计数后再跨容器和副本分别求和。
- `throttled_share` 为两项合计数之比，保留小比例。例如两个副本分别有 `2/10` 和 `0/90`，部署合计为 `2/100`，占比 2%。这个数描述采样到的 CFS 周期，无法直接换算为请求耗时。

## 怎样区分零与缺数

| 示例 | 占比 | 解释 |
| --- | --- | --- |
| `0/90` | `0.0` | 观测到 90 个周期，没有受限周期 |
| `0/0` | `null` | 采样已刷新，窗口内没有可作分母的周期，记为 `no_periods` |
| `null` | `null` | 缺少可比样本或计数异常，查该行 `issues` |
| 整张表为空 | 无行 | 查顶层 `cadvisor` 中该视图的 `first` 和 `second` |

每行的 `coverage.replicas` 是两次采集所见 Pod 的并集大小。`coverage.cpu` 和 `coverage.cfs` 分别是能计算该列的副本数。只要有一个可见副本缺少配对，该列部署合计就留空。CPU 与 CFS 独立判断。节点列表不可用、节点集合变化或任一节点采集失败时，可能还存在完全不可见的副本，两列都不公布合计。即使采集正常，覆盖数也不能证明达到了期望副本数。

| 原因字段 | 含义 |
| --- | --- |
| `missing_baseline`、`missing_followup` | 只在结束或开始时看到该 Pod 或容器。不会把新 Pod 的累计值当作本窗口增量 |
| `ambiguous_node`、`node_changed` | 多个节点同时报告同一对象，或对象所在节点变化 |
| `cpu_*`、`cfs_*` | 受影响的列。`series_changed` 表示序列身份变化，`counter_reset` 表示计数回退，`not_refreshed` 表示时点未前进，`missing_timestamp` 表示缺少有效时点 |
| `cfs_window_mismatch`、`cfs_unpaired_series`、`cfs_invalid_counts` | 两个计数器窗口不同、来源不配对，或受限周期超过全部周期 |
| `node_list_unavailable`、`incomplete_node_scrape`、`node_set_changed` | 节点列表不可用、部分节点没有返回 CPU 序列，或两次的节点集合不同 |

`cadvisor` 为每次采集记录查询到的节点数 `nodes`、该命名空间可见的键数 `keys` 和 `issues`。能访问各节点但一个相关键也看不到时记为 `no_samples`。空表或缺数会在验证命令行显示为 `unavailable`。

## 历史记录与测试

旧记录保留原字段及原值。没有版本号时，不能假定结果已合并多个副本。旧版可能把新 Pod 的累计值算进窗口，或只保留最后一个副本。读取旧表时要同时检查分母，即使旧占比为零，`0/0` 也无法证明没有限流。只剩聚合值的历史文件无法补回身份和缺失副本，不能按新口径重算。

以下测试只使用合成计数器和模拟采集，覆盖节点访问全部失败时告警批处理的落盘结果。

```sh
python -m pytest tests/test_throttling_validation.py tests/test_pod_metrics.py tests/test_alert_batch.py
```
