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

## 覆盖范围

脚本从 [monitor.yaml](../monitoring/business-probe/monitor.yaml) 和 [amount-rules.yaml](../monitoring/business-probe/amount-rules.yaml) 直接读取 `PrometheusRule.spec.groups`，在临时目录中调用 [promtool check rules](https://prometheus.io/docs/prometheus/latest/configuration/recording_rules/) 和 [promtool test rules](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)。测试使用 15 秒求值间隔。[输入夹具](../monitoring/business-probe/fixtures/alerts.yaml) 每个时点只列期望触发的告警和标签，脚本自动为其余规则补齐空结果，确保额外告警也会使测试失败。

本次真实执行验证了 10 条规则、15 个情景和 250 个逐时点断言。脚本还会给两个真实指标生成器分别提供空输入和含异常的模拟输入。四份快照经标准输入传给默认严格检查的 `promtool check metrics`。空探针只输出三个指标族，首笔完成后输出六个。金额快照固定十个指标族和 38 条时间序列。每个指标族都要有唯一的 HELP 说明和 TYPE 声明。

单独运行 pytest 可检查样例配置、规则清单、测试构造及指标族声明。实际 PromQL 求值和原生指标检查仍需运行上面的第一条命令。

| 条件 | 期望 |
|---|---|
| 没有安装、探针期望副本为零、金额组未配置专用抓取目标 | 保持静默，残留旧结果也不能触发业务告警 |
| 已启用、结果正常 | 不告警，同名旧实例的异常不能借用新实例的时间戳 |
| 已启用但无探测结果、首次探测未完成或机器时钟在未来 | 连续 1 分钟缺失后触发 SyntheticCheckoutMissing |
| 购物车残留、商品数量错误、页面金额不一致 | 在新鲜观测上分别触发，恢复后清除 |
| 最近一次探测为 failed 或 unknown | 连续 1 分钟后触发 SyntheticCheckoutInconclusive，缩容为零立即解除 |
| 上次完成时间距今恰好 180 秒 | 过期即停止报告旧异常，持续缺失 1 分钟后触发停报告警 |
| 专用金额采集目标不可达、同一 job 中一个实例缺失快照、快照不完整 | 分实例报告 SyntheticAmountReplayInconclusive，不可达时抑制遗留的金额异常 |
| 页面无误但模拟扣款不对、页面偏差但扣款正常、明细错但总额相等 | 按各自指标触发，保留部分不完整数据中已确认的异常 |

## 如何避免未启用时误报

修正前两组规则在任何目标都不存在时，仍会因为空时间序列触发停报和金额缺失告警。仅做语法检查发现不了这个问题。现在探针以 [kube_deployment_spec_replicas](https://github.com/kubernetes/kube-state-metrics/blob/main/docs/metrics/workload/deployment-metrics.md) 标记是否启用。若 kube-state-metrics 本身停报，规则无法区分停报与未安装，因此会静默。需要另行监控指标采集系统本身。探针设计为单副本，停报检查针对整个探针服务。

金额规则按 `job="boutique-amount-lab"` 的 `up` 指标判断是否有专用目标。完全移除目标会停用告警。金额快照属于离线重放，缺少原始金额事件时间，不能用抓取时间判断订单是否仍然新鲜。

脚本还检查 [kps-values.yaml](../monitoring/kps-values.yaml) 的选择器、求值间隔、空接收器和非空告警路由，以及 [sandbox.yaml](../monitoring/business-probe/sandbox.yaml) 的零副本默认值、服务标签和端口。当前送入 Holmes 的路由同时要求告警名匹配 Boutique 前缀且 namespace 是 boutique。专用规则均以 Synthetic 命名，默认回退接收器为 null。此检查仅针对仓库中的配置，没有验证线上配置、Prometheus Operator 的实际标签或 Alertmanager 的运行时投递。

启用探针会发出合成业务流量，可能间接触发原有延迟和 HTTP 500 告警。请按[探针说明](BUSINESS_PROBE.md)在独立的模拟环境使用，实验阶段保持原接收器仅记录或停用模型调用。
