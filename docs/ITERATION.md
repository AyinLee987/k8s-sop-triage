# 从一条排障轨迹开始复核

本轮保留 HolmesGPT 的只读排障流程。在调查结束后，先在本地回看工具调用和结论。能用已有证据纠正的，只产生一份候选报告。缺少信息时明确指出还需查什么。另用购物车实验检查能否在相同查询预算内替换一个错误动作。

## 从哪里看

| 想确认的问题 | 入口 | 证据边界 |
| --- | --- | --- |
| 哪一步第一次有证据说明选错了 | [购物车演示与本地报告](BUSINESS_DEMO.md) · [干预规则](TIMELINE_INTERVENTION.md) | 合成对照，单条最多四次查询 |
| 哪一轮拿到了哪些证据 | [逐轮回放](TRAJECTORY_TIMELINE.md) · [日志时间窗](LOG_WINDOW.md) | 24 条 FL 学习记录，应用时间与采集时间可能不同 |
| 如何利用历史 Holmes 记录 | [轨迹复核](TRAJECTORY_REVIEW.md) · [日志参数干预](LOG_QUERY_GUARD.md) | FL 学习集，默认无模型调用，候选不能执行修复 |
| 查询窗口为何有时为空 | [上游机制与毫秒修正](LOG_WINDOW_REPRO.md) | 合成输入下运行锁定的原函数。正式实验默认关闭 |
| 怎么区分改对、改错和弃权 | [本地配对盲评](REVIEW_PAIRS.md) | 统一计算同一道题的多次调查，缺失不补分 |
| 怎样防止失败调查触发修复 | [运行失败处理](PILOT_FAILURES.md) | 校验退出状态、报告与对应批次 |
| 钱主要花在哪些请求 | [用量拆解](TRAJECTORY_COST.md) · [日志截取](LOG_PREVIEW.md) · [控制启动次数](BATCH_RECOVERY.md) | 记录中的输入、缓存输入与输出分开计量 |
| 为什么页面返回 200 仍然出错 | [购物车](BUSINESS_FAULTS.md) · [金额](BUSINESS_AMOUNT.md) · [对账](AMOUNT_MONITOR.md) | 固定版本程序、本地模拟支付和内存存储 |
| 怎样排除猜题和证据缺失 | [多会话调查](BUSINESS_CHALLENGE.md) · [终步复核](CART_REVIEW.md) · [多订单时间线](BUSINESS_TIMELINE.md) | 题目、工具数据和评估答案分开 |
| 探针自己挂了怎么发现 | [业务探针](BUSINESS_PROBE.md) · [Prometheus 检查](PROMETHEUS_CHECKS.md) | 默认零副本，仅在隔离实验环境启用 |
| 怎样避免同一事故多次收费 | [告警接收器](RECEIVER_RELIABILITY.md) · [告警配置](ALERTING.md) | 先保存名额，再发起诊断 |
| 如何区分 CPU 限流与采样缺失 | [Pod 指标](POD_METRICS.md) · [注入验证](THROTTLING_VALIDATION.md) | 按容器时间间隔算速率，跨副本合并计数。V4 只展示 Pod 汇总 |
| 改完后是否真的恢复 | [请求观测](OBSERVATION.md) · [修复与撤销](LOOP_SAFETY.md) | 失败时停止，撤销后重新采集 |

## 最快的复现路径

在仓库根目录使用 Python 3.11 或以上，以下步骤无需集群、SDK 或付费模型。输出均写到新的临时目录。第二部分只取 FL 文件，必须有本地学习记录。

~~~powershell
$here = Join-Path $env:TEMP ("triage-" + [guid]::NewGuid())
python -m experiments.business.demo "$here/demo"
python -m experiments.business.report "$here/demo" "$here/compare.html"
Start-Process "$here/compare.html"

python scripts/trajectory_review.py results/holmes_batch/v4-learn-S0 --out "$here/holmes"
python scripts/trajectory_timeline.py --out "$here/steps.html"
Start-Process "$here/steps.html"
python scripts/trajectory_cost.py --out "$here/usage"
Get-Content "$here/holmes/local/summary.json"
Get-Content "$here/usage/report.md" -Encoding UTF8
~~~

个人电脑或集群外的可信处理端保留原始记录、映射和评分。需要模型复核时，单独的复核环境只收到一个匿名包，不挂载仓库、集群配置或原日志。具体传输边界和命令见[复核机说明](TRAJECTORY_REVIEW.md)。送交模型的动作默认关闭。尚未验证独立远端主机的部署。

## 2026-12-15 开发结果

**历史调查**　原 V4 学习样本共 8 题 24 次，原判通过 16 次，平均 66.7%，三遍全对 3 题，每通过一次约 233.8 万 token。上述数字沿用既有判分。没有重判历史题或把新增题混入 V4。

在 898 次调用中，找到了 5 次无法解析的日志查询参数，以及两次只有一个参数变化、后来能查到内容的重试。其中一个例子中，首次请求把字符串 null 用作过滤词，过滤前有 1876 条，同一固定窗口改为空值后查询成功。可以定位到工具调用，无法由此断言最后的根因一定会改变。24 条轨迹目前有 19 条需核查、3 条未触发规则、2 条报告结构损坏。核对日志与采样的先后顺序后，原先唯一的边车降级建议也只保留提示。当前无需外部模型调用，尚无真实准确率提升的证据。

**日志精度**　9 次起止位于同一个整秒内的亚秒查询全都没有可见正文。只有一次可严格比较的放宽窗口操作。锁定的 Holmes 日志过滤函数在合成实验中将 500 至 830 毫秒缩成了 0 至 0 毫秒，漏掉三条。可选修正让三条都能显示，未证明每条历史空窗的原因或最终判分会改变。

**测试开销**　历史 475 次模型请求共 3741 万 token，输入中约 94.2% 命中缓存。同一轨迹中没有发现参数和正文都完全相同的成功调用。长历史会反复进入模型上下文，截掉历史也可能损失缓存和关键证据。下一轮对照应同时量费用、证据保留和原先通过题的回退。

**业务实验**　本地启动固定版本的 frontend、checkoutservice 和 cartservice。商品、配送、付款与邮件由本地程序模拟。四种故障都能让用户看到下单成功却仍有购物车残留。对账实验的 63 笔公开合成交易中，22 笔模拟扣款金额错误，其中 18 笔的两个页面金额一致。只比对页面会漏掉这些错误。数字来自主动注入的场景，不能估计线上发生率。

**重放对照**　修订 3、默认种子下，人为混淆成功订单和最后尝试时，7 条只靠原证据即可修正。人为固定查清空入参时，9 条都需要替换最后一次查询。完整规则对照的 15 条保持原答。旧版结果见[历史对照](TIMELINE_INTERVENTION.md)，请区分修订号。多次组合相同来源不增加独立样本。

## 下一轮的验收标准

1. 对自然失败先标注可证明的错误步。能确认的参数错误、可疑的调查决策、最终归因过度分开统计。同轮并发调用之间不能借用尚未返回的证据。
2. 在相同题目和成本上限下比较原调查、通用复核和有针对性的复核。按题配对报告改对、改错、保持、弃权和缺失，另报定位误差及新请求数。
3. 业务题保留正常交易、重试恢复、采样缺口和证据不足。优先取得不同真实实现的自然失败样本。现有练习题用于验证系统是否按预期工作，独立检验仍需冻结方案后另做。
4. 部署前在隔离环境验证容器间的文件锁、日志采集标签、告警路由和模型端传输边界。当前离线验证没有修改任何运行中的集群。
