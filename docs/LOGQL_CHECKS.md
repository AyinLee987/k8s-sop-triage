# 用本机 Loki 检查 Boutique 的告警表达式

**仓库规则已改用低基数版本，按请求 ID 去重只用于对照。** 在 Loki 3.6.20 上，按请求 ID 分组的查询遇到 501 个不同错误 ID 就返回 HTTP 400。按路径与状态分桶的查询能处理这组数据，也能避免拒卡掩盖其他路径或其他 5xx。它仍按日志条数估算下单 500，不能用来证明系统已经恢复。

脚本直接读取 [ConfigMap 中的三条表达式](../monitoring/loki-rules-boutique.yaml)，不部署规则，不连接集群、真实日志、告警接收器或模型。测试的是每个时间点的表达式结果，未模拟持续 1 至 2 分钟的 `for`、通知、采集丢包、转发或查询并发。

## 复跑

[仓库的 Loki 配置](../monitoring/loki-values.yaml) 固定 chart 7.7.0，对应 [上游 Chart.yaml](https://github.com/grafana/loki/blob/helm-loki-7.7.0/production/helm/loki/Chart.yaml) 的 3.6.20。取 [Grafana 官方发行包](https://github.com/grafana/loki/releases/tag/v3.6.20)，解压前用 [官方 SHA256SUMS](https://github.com/grafana/loki/releases/download/v3.6.20/SHA256SUMS) 核对压缩包。本次已分别核对两个平台的压缩包并运行解压出的程序。

| 压缩包 | SHA-256 |
| --- | --- |
| `loki-windows-amd64.exe.zip` | `98df81b5726ca29f869a05ab7e04c3f5362b7abfd5b9e45c124da03f487c493c` |
| `loki-linux-amd64.zip` | `316200fd976330283b006cd8403fdf904cd8916b4ae054afe00f6a594d57b10f` |

在仓库根目录，用带 PyYAML 的 Python 执行。前两行分别检查脚本和路由契约、打印当前三条表达式。最后一行需要已核验的二进制，可传 `--report` 指定一个尚不存在的 JSON 文件。报告只写窗口名、聚合值和已识别的错误类型。

```powershell
python -m pytest tests/test_logql.py tests/test_loki_cohort.py -q
python -m monitoring.logql.check --print-current
python -m monitoring.logql.check --loki "$env:TEMP\boutique-loki-20261215\loki-windows-amd64.exe"
```

```bash
python3 -m monitoring.logql.check --loki /path/to/loki-linux-amd64 --report /tmp/new-logql-report.json
```

[启动器](../monitoring/logql/local_loki.py) 仅向新进程的 127.0.0.1 随机端口发请求，关闭遥测，使用内存环和临时文件存储，结束后清理。没有远端 URL 或自定义日志参数。启动时检查版本和默认 `max_query_series=500`，不调高上限。为一次性写入数小时合成数据，把 `max_chunk_age` 设为 24h 并让查询包含所有仍在写入端的窗口。每个窗口间隔 6 分钟，先对原始行数逐窗核验，再执行完全相同的 [即时查询](https://grafana.com/docs/loki/latest/reference/loki-http-api/#query-logs-at-a-single-point-in-time)。

## 实测结果

Windows AMD64 和 Linux AMD64 各通过 **50 个合成窗口、400 个表达式检查、50 个原始行数检查**。[测试矩阵](../monitoring/logql/check.py) 逐项核对[旧版三条表达式](../monitoring/logql/baseline.yaml)、当前三条表达式、一条按 ID 分组的对照、一条坏行诊断。报告中当前规则沿用 segmented、slow_guard、checkout_guard 三个字段，旧版对照使用 errors、slow、checkout，空向量省略。表里的“无”表示 `> 2` 条件未命中，不代表错误数为零。

| 5 分钟内输入 | 旧版 | 当前规则 | 按 ID 对照 |
| --- | ---: | ---: | ---: |
| 4 笔正常拒卡，均有 ID | 无 | 无 | 无 |
| 3 条其他路径 503、1 笔正常拒卡及其重复错误行 | 无 | 3 | 3 |
| 3 条其他路径 500 或 3 条下单 502，混入一条同 ID 的拒卡 | 无 | 3 | 3 |
| 3 条下单 500，混入一条其他 ID 的拒卡 | 无 | 无 | 3 |
| 同一条 503 的完成行重复 3 次 | 3 | 3 | 无 |
| 3 笔正常拒卡，全部无 ID | 无 | 无 | 3 |
| 500 个不同错误 ID | 500 | 500 | 500 |
| 501 或 2,000 个不同错误 ID | 501 或 2,000 | 501 或 2,000 | HTTP 400 |
| 1,000 笔有 ID 的拒卡与 3 条其他错误 | 3 | 3 | HTTP 400 |

[当前规则](../monitoring/loki-rules-boutique.yaml) 计算 `其他 5xx 条数 + max(下单 500 条数 − 下单拒卡条数, 0)`。拒卡行须为下单路径、`request error`、错误字段命中明确卡种拒绝文本。数值过滤后的空结果通过 `or vector(0)` 补零。拒卡无法冲掉下单 502、其他路径 500 等错误。当前规则没有按 ID 分组，实测覆盖上表规模，未做内存和吞吐压测。

[按 ID 对照](../monitoring/logql/keyed.logql) 对 ID、路径和状态分组，用 `unless on` 排除同 ID 的下单拒卡 500，最后用 `count` 收为单值。无 ID 的完成行全部保守计数。原生引擎仍会检查中间序列数，超限时整个查询失败。不要把这个对照直接部署为告警。

## 坏行和恢复判定

- 一条末尾截断、仍包含状态和耗时的 JSON 会让旧版三条规则都返回 HTTP 400。当前规则保留同窗 3 个有效错误，[坏行诊断](../monitoring/logql/quality.logql) 返回 1。诊断只统计带有 `request complete` 标记的异常记录，未部署成告警。
- 比例的分子和分母要求相同的有效路径、状态与耗时。耗时限非负十进制且小于 2⁶³ 毫秒，转换后再过滤 `__error__`。混入一条坏耗时时，仍能算出有效的 501 ms 中位数和 100% 慢请求比例。三个状态为 500 但耗时坏掉的请求仍计作三个错误。
- 在两分钟窗口中，180 ms 的请求计为慢。1/20 恰好 5% 不触发，1/19 会触发。下单耗时 199 和 202 ms 得到 200.5 ms。两个固定模拟会话和 `b05e0001-` 业务探针前缀被排除，丢失会话时无法识别这两类流量。当前规则还排除精确的 `/_healthz` 或两种健康检查会话。给 19 次业务请求额外加入一次健康检查，旧规则的 1/20 不满足告警条件，当前规则的 1/19 仍满足。详见[健康检查对恢复判定的影响](HEALTH_SCOPE.md)。
- 同一路径下，重复或不同 ID 的拒卡、跨窗错配、混杂有无 ID 仍可能掩盖真实 500。重复完成行仍可能抬高错误数或改变延迟分布。无错误路径字段的旧拒卡不核销。低基数查询无法判断矛盾记录是否来自同一次请求。
- 空窗、只剩无效数据、三次下单 422 都可能没有业务告警。按照 [恢复标准](OBSERVATION.md)，还要核对样本至少 30 条、慢请求占比不超过 2%、至少一次成功下单、有效 5xx 和其他未核销的下单失败清零、下单中位数不超过 200 ms 等条件，保留请求级匹配和数据质量检查。告警安静不能替代这些证据。

旧版文件只保存表达式，不含告警定义。正式规则的名称、阈值、等待时间和路由标签均保留，未增加告警。本次没有向集群部署，实际运行的版本取决于各集群最后应用的配置。

## 按副本查看慢请求

值班时先看有效行数，再看慢行数和比例。在仓库根目录执行以下命令打印 LogQL，使用与告警相同的评估时刻在 Grafana Explore 做即时查询。脚本只读本地 ConfigMap，不访问 Loki。省略 `--query` 打印该范围的所有表达式。

~~~powershell
python -m monitoring.logql.pod_slow --query total
python -m monitoring.logql.pod_slow --query slow
python -m monitoring.logql.pod_slow --query ratio
python -m monitoring.logql.pod_slow --query unassigned_total
~~~

| 范围 | 输入 | 用途 |
|---|---|---|
| `--scope alert`，默认 | 原慢请求规则最近 2 分钟的有效前端完成行 | 查哪些 Pod 的日志里慢请求比例高，以及各自有多少样本 |
| `--scope cart` | 最近 12 分钟的 POST /cart | 比较加购工单。另有 `three` 和 `three_slow`，分别统计 100 至 999 和 180 至 999 的三位整数毫秒行 |

- `total` 和 `slow` 分别算有效行、耗时至少 180 毫秒的行。成功返回时，`ratio` 仅对有有效分母的 Pod 补零，值 0.05 表示 5%。若查询失败、出现警告或没有有效分母，不能当作健康。总比例用分子之和除以分母之和。不要平均各 Pod 的比例。
- 没有来源标签的流单列，用 `unassigned_total` 和 `unassigned_slow`，加购另支持 `unassigned_three` 和 `unassigned_three_slow`。重算全体数量时也要包含这一组。所有查询须核实同一时点与来源，独立请求间可能有日志补入。只数日志行，无请求号去重。
- [本项目的 Alloy](../monitoring/alloy-values.yaml)已采集 Pod 名。先在流选择器中判断标签是否存在，再解析 JSON。按[同名字段处理规则](https://grafana.com/docs/loki/latest/query/log_queries/)和[聚合语义](https://grafana.com/docs/loki/latest/query/metric_queries/)，保留分组需要的标签。Pod 名也可能有[高基数](https://grafana.com/docs/loki/latest/get-started/labels/cardinality/)，仅用于范围受限的诊断。没有加索引，没有按 UID 区分同名重建，不能据此直接确认根因。
- [打印工具](../monitoring/logql/pod_slow.py)从当前慢请求表达式派生，对不同分子分母、阈值或窗口结构不匹配会拒绝生成。没有改告警、评估间隔或持续条件。若要核对恢复仍须按原验收规则取证。

### 本机复现

用同一份核验过的 Loki 3.6.20，执行 `python -m monitoring.logql.pod_slow_repro --loki <本机可执行文件>`。[9 组合成窗口](../monitoring/logql/pod_slow_repro.py)分别核对原始写入、分子、分母、比例与原告警即时结果。每组相隔 15 分钟。

| 两个 Pod 的慢行数 / 有效行数 | 全体 | 哪些 Pod 超过 5% |
|---|---:|---|
| 3/40 和 1/40 | 4/80 | 第一个 |
| 2/40 和 2/40 | 4/80 | 都没有 |
| 1/40 和 3/40 | 4/80 | 第二个 |
| 1/1 和 0/19 | 1/20 | 第一个 |
| 1/1 和 0/18 | 1/19 | 第一个 |

最后两行只差一条快请求。全体即时条件从不满足变成满足。两者第一个副本都只有一条记录。另核实仅有健康检查、探测和无效日志时没有有效分母，正文里的 `pod` 不覆盖来源，缺标签流不借用正文归属，501 个不同请求号未造成请求级分组。混合时长、GET 和下单对照中，前端共 11 行、6 行慢，加购 9 行、4 行慢，其中只有 2 行同时是三位整数毫秒。

### 判断加购候选页能提供多少证据

在同一时刻打印并查询 `--scope cart` 的 `total`、`three` 和 `three_slow`，分别看全部加购、可取的三位整数毫秒行和其中达到 180 毫秒的行。在一笔一行、同一时段和同一留存输入、筛选一致的前提下，`three` 不超过行数上限才可能完整展示。要靠这批记录举证慢请求占全部加购的比例严格超过 5%，还需 `20 × three_slow > total`。不能用 `three` 当分母。即使 `slow` 够多，仍可能有部分记录耗时超过三位数。

[第 992 阶段的对照](DECISION_DRIFT.md#第-992-阶段--每个副本慢请求数相同哪一页还能举证)让两个副本都跨过慢请求阈值，用上述查询区分只有哪一页能举证。若无法确认两套来源一致，只作排查线索，不据此承诺补取结果。

### 两边取到的是同一批请求吗

即使 `total`、`slow`、`three`、`three_slow` 都一样，比较来源之前仍要核对窗口。以下命令只打印两个 [Loki 范围查询](https://grafana.com/docs/loki/latest/reference/loki-http-api/#query-logs-within-a-range-of-time)的参数。每条最多返回一条固定标记。将 Pod、实际执行模式和时间换成要检查的值。原始请求中的时刻不足以推断执行模式。

~~~powershell
python -m monitoring.logql.pod_edges --scope cart --mode upstream --pod frontend-q6k --start 2026-12-19T12:00:00.500Z --end 2026-12-19T12:12:00.500Z
~~~

1. [生成器](../monitoring/logql/pod_edges.py)接受 2024 至 2037 年、整毫秒对齐的绝对 UTC 时间，结尾为 Z。用 `cart` 查 12 分钟加购，用 `alert` 查 2 分钟前端。执行模式可选固定版 `upstream` 或实际启用的 `fixed-ms-v1`。限项目支持的单个 frontend Pod 名。
2. 与前面的即时查询对照时，评估时刻用 `metric_at_ns`。在已有授权的只读 Loki 客户端中分别以 `probes` 的两份 `params` 做 GET 请求，使用返回的 `path`。保留十进制纳秒字符串，用 URL 参数编码，避免界面或浮点数将它们舍入到相同时刻。
3. `edge` 表示时段哪一侧，`only` 表示仅按时间规则该段只会归入工具或指标。对相同来源、相同过滤范围的记录，如果查询返回 `edge` 标记，这个边界有必要逐笔复核。这里沿用有效完成行的分母，快行也可能改变结论。命中不等于现场工具必然拿到这条记录。不能按命中次数修正分子或分母。
4. [固定格式和标签保留](https://grafana.com/docs/loki/latest/query/log_queries/)只需留下 Pod、时间和存在性标记。不要转发原始 API 响应。两条请求都须成功且没有警告。任一失败、精度不足、查询未结束的时间窗、实际来源或执行模式未知时保留未知。均未命中也只能说明本次 Loki 边界未见匹配行。时钟漂移、日志缺失、同名重建、工具截断和不同过滤式仍可能改变取证结果。

[本机对照](DECISION_DRIFT.md#第-994-阶段--只查两个时间边界能找到哪些差异)包括右侧只有 1 纳秒和跨午夜的情况。没有给实时 Agent 自动增加查询。
