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
