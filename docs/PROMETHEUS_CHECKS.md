# 业务探针和金额对账规则的离线验证

在仓库根目录执行。脚本读取仓库中的 YAML，构造本地输入，使用实际指标生成器并调用已有的 promtool。无需 Kubernetes、Docker、浏览器、付费模型或联网。Python 需要项目中的 PyYAML。

```powershell
python monitoring/business-probe/check_rules.py --promtool C:\tools\prometheus\promtool.exe
python -m pytest tests/test_business_probe.py tests/test_amount_monitor.py
```

如果 promtool 在 PATH 中，第一条命令可省略整个 `--promtool` 参数。脚本不会自动下载或安装工具。本轮使用[官方发行版](https://prometheus.io/download/) Prometheus 3.17.0 Windows amd64。下载后先核验 [3.17.0 校验和](https://github.com/prometheus/prometheus/releases/download/v3.17.0/sha256sums.txt)，只提取压缩包内的 promtool.exe。验证过的 `prometheus-3.17.0.windows-amd64.zip` 的 SHA-256 如下。

```text
855e5b8faef5b332da9ee49dd18cb14eaa8e215cdccf0a7e54c3f24cec39f3d9
```

## 商品目录与推荐调用

复核已有导出的步骤见[告警说明](ALERTING.md#离线核对商品目录与推荐调用)。验证查询链路时，从上述已校验的同一包另取 prometheus.exe，运行下列命令。

```powershell
python -B -I -S tests/obi_rpc_loopback.py --promtool C:\tools\prometheus\promtool.exe --prometheus C:\tools\prometheus\prometheus.exe
python -m pytest tests/test_obi_rpc.py tests/test_monitoring_ci.py
```

脚本用 promtool 将合成计数写进临时库，启动仅监听 127.0.0.1 且不抓取任何目标的 Prometheus。执行工具打印的原始查询，核对 32 条序列、8 组结果、每组 8 次采样和 7 次新增调用。查完关闭进程并清除临时目录。未运行 OBI 采集器，也没有读取集群数据。

## 覆盖范围

脚本从 [monitor.yaml](../monitoring/business-probe/monitor.yaml) 和 [amount-rules.yaml](../monitoring/business-probe/amount-rules.yaml) 直接读取 `PrometheusRule.spec.groups`，在临时目录中调用 [promtool check rules](https://prometheus.io/docs/prometheus/latest/configuration/recording_rules/) 和 [promtool test rules](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)。测试使用 15 秒求值间隔。[输入夹具](../monitoring/business-probe/fixtures/alerts.yaml) 每个时点只列期望触发的告警和标签，脚本自动为其余规则补齐空结果，确保额外告警也会使测试失败。

本次真实执行验证了 11 条规则、21 个情景和 528 个逐时点断言。脚本还会给两个真实指标生成器分别提供空输入和含异常的模拟输入。五份快照经标准输入传给默认严格检查的 `promtool check metrics`。空探针只输出五个指标族，首笔完成后输出九个。金额快照固定十个指标族和 38 条时间序列。每个指标族都要有唯一的 HELP 说明和 TYPE 声明。

单独运行 pytest 可检查样例配置、规则清单、测试构造及指标族声明。实际 PromQL 求值和原生指标检查仍需运行上面的第一条命令。

| 条件 | 期望 |
|---|---|
| 没有安装、探针期望副本为零、金额组未配置专用抓取目标 | 保持静默，残留旧结果也不能触发业务告警 |
| 已启用、结果正常 | 不告警，同名旧实例的异常不能借用新实例的时间戳 |
| 已启用但无探测结果、首次探测未完成或机器时钟在未来 | 连续 1 分钟缺失后触发 SyntheticCheckoutMissing |
| 购物车残留、商品数量错误、页面金额不一致 | 在新鲜观测上分别触发，恢复后清除 |
| 结账未确认且发生时间有效 | SyntheticCheckoutUnconfirmed 立即触发，同一笔不重复触发通用失败提示。下一笔正常不提前清除 |
| 其他 failed 或 unknown，或旧版探针没有新指标 | 持续 1 分钟后触发 SyntheticCheckoutInconclusive，缩容为零立即解除 |
| 上次完成时间距今恰好 180 秒 | 过期即停止报告旧异常，持续缺失 1 分钟后触发停报告警 |
| 专用金额采集目标不可达、同一 job 中一个实例缺失快照、快照不完整 | 分实例报告 SyntheticAmountReplayInconclusive，不可达时抑制遗留的金额异常 |
| 页面无误但模拟扣款不对、页面偏差但扣款正常、明细错但总额相等 | 按各自指标触发，保留部分不完整数据中已确认的异常 |

## 结账观察中断如何计时

[Prometheus 的 `for` 计时](https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/)跟随每个告警实例。原规则直接保留 `status`，同一探针从 `failed` 切换到 `unknown` 时，旧实例消失，新实例从头等待。新增回归场景从第 15 秒起每分钟切换一次，原规则在第 75、135、195 和 240 秒全部漏报，结果仍然新鲜，因而也不会触发停报告警。

现在先校验启用状态、结果时效、同笔结账是否未确认，再用 [`max without (status)`](https://prometheus.io/docs/prometheus/latest/querying/operators/#aggregation-operators) 保留其他目标标签。上述四个时点均报警，第 60 秒仍在等待，第 255 秒出现成功结果后解除。另一个实例接替时需要重新等待 1 分钟。专门的未确认告警仍在第一个可见时点触发，同时打断本笔通用告警的计时。

**标签变更**　`SyntheticCheckoutInconclusive` 不再输出 `status`。若已有自定义看板或静默条件按该标签筛选这条告警，需要更新过滤条件。查明本次是请求失败还是结果无法判断，可在对应时点查询 `boutique_probe_last_status{status=~"failed|unknown"} == 1` 并核对实例。导出指标、其他告警和自动诊断路由不变。

## 如何避免未启用时误报

修正前两组规则在任何目标都不存在时，仍会因为空时间序列触发停报和金额缺失告警。仅做语法检查发现不了这个问题。现在探针以 [kube_deployment_spec_replicas](https://github.com/kubernetes/kube-state-metrics/blob/main/docs/metrics/workload/deployment-metrics.md) 标记是否启用。若 kube-state-metrics 本身停报，规则无法区分停报与未安装，因此会静默。需要另行监控指标采集系统本身。探针设计为单副本，停报检查针对整个探针服务。

金额规则按 `job="boutique-amount-lab"` 的 `up` 指标判断是否有专用目标。完全移除目标会停用告警。金额快照属于离线重放，缺少原始金额事件时间，不能用抓取时间判断订单是否仍然新鲜。

脚本还检查 [kps-values.yaml](../monitoring/kps-values.yaml) 的选择器、求值间隔、空接收器和非空告警路由，以及 [sandbox.yaml](../monitoring/business-probe/sandbox.yaml) 的零副本默认值、服务标签和端口。当前送入 Holmes 的路由同时要求告警名匹配 Boutique 前缀且 namespace 是 boutique。专用规则均以 Synthetic 命名，默认回退接收器为 null。此检查仅针对仓库中的配置，没有验证线上配置、Prometheus Operator 的实际标签或 Alertmanager 的运行时投递。

启用探针会发出合成业务流量，可能间接触发原有延迟和 HTTP 500 告警。请按[探针说明](BUSINESS_PROBE.md)在独立的模拟环境使用，实验阶段保持原接收器仅记录或停用模型调用。

## GitHub Actions

[独立工作流](../.github/workflows/monitoring.yml)对推送到 `main` 的提交和拉取请求采用同一份[路径过滤](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onpushpull_requestpull_request_targetpathspaths-ignore)清单。规则样例、探针、指标导出、检查脚本、相关测试或工作流本身发生变化时才触发。也可手动运行。只改说明文档或实验结果不会触发这项检查。由于有路径过滤，合并时不宜将该工作流设为每个拉取请求都必需的检查。

工作流使用 Ubuntu 24.04、Python 3.13 和 PyYAML 6.0.3。checkout 与 setup-python 按提交哈希固定。仓库权限只读，不持久化检出凭据，不需要实验密钥、模型、容器或 Kubernetes。下载步骤只从 GitHub 的 [Prometheus 3.17.0 官方发行版](https://github.com/prometheus/prometheus/releases/tag/v3.17.0) 获取 Linux amd64 包，在临时目录先核验 SHA-256，再解出 promtool 和 prometheus。依次运行下单与金额、商品页、RPC 回环三项检查。

升级工具时，请同时更新工作流里的 `PROM_VERSION` 和 `PROM_SHA256`。从[官方下载页](https://prometheus.io/download/)或相应发行版的 `sha256sums.txt` 核对 Linux amd64 归档的校验和。Windows ZIP 的校验和不能用于 Linux 包。可运行 `python -m pytest tests/test_monitoring_ci.py` 离线检查路径、权限、哈希固定及执行顺序。
