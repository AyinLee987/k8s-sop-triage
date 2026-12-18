# 定位最早能证实的错误决策

运行 [v2 时间线调查](BUSINESS_TIMELINE.md) 后，用已有调查轨迹区分两种问题。第一种是查对了订单却在报告里把拒付的订单写成成功扣款，直接复核现有证据即可。第二种是错过关键取证机会，需要替换查询并在相同预算下重新运行剩余步骤。

## 何时能归责到某一步

工单规定四次查询，完整证据也需要四个来源。账本和活动记录需要调查同一会话。下单链路必须指向投诉时已成功扣款的最后一单。最后一份依据取决于首次清空操作，可能需要查询采集范围、实际调用入参或重试记录。

`triage/timeline_review.py` 每次只看当前查询及其之前的答复。若已知首次清空明确失败，第四次仍查写入键，会用完剩余名额却缺少重试结果。因此能在看第四次返回前标记这个错误。对两种都有效的调查顺序不判错。缺少前提、看不出选择是否合理时保留原记录并弃权。

如果四次调查都合理，最后才把订单编号写错，定位在第五步提交。记录只支持判断输出错误发生的位置，不能推断模型第一次产生错误想法的时刻。

## 适用版本

当前复核只对 prompt_revision=3 的工单做自动干预。失败调用的重试报告现在带首次清空的用户参数，便于与下单读取核对。同键、成功响应和之后的回读都需要验证。若只有加购、缺少加购前的空车回读，则不能仅凭非空购物车判定清空无效。旧批次仍能按原协议评分，复核返回 legacy_evidence 并保留原结论。下文历史结果不应作为新版运行预期，当前可复现的对照见[离线演示](BUSINESS_DEMO.md)。

## 受控实验

使用同一份未修改的 $suite 和 $attempts。首次复核只用已经看过的数据，第二次允许分支。每个分支都在新目录保存原始调查前缀、替换动作、复核报告和新轨迹。

~~~powershell
$closed = Join-Path $env:TEMP ("timeline-closed-" + [guid]::NewGuid())
$fork = Join-Path $env:TEMP ("timeline-fork-" + [guid]::NewGuid())
python -m experiments.business.intervention review $suite $attempts $closed
python -m experiments.business.intervention review $suite $attempts $fork --allow-branch
python -m experiments.business.intervention compare $suite $attempts $closed
python -m experiments.business.intervention compare $suite $attempts $fork
~~~

管理端独立重放原始查询并核对答复，拒绝缺少提交或篡改的记录。核验调用不会增加诊断者看到的证据。允许分支时从标记的决策开始丢弃后缀，只依据保留的前缀和新取得的答复继续。每个分支的总调查长度仍不超过四次。branch_queries 统计分支实际重查次数，包含与丢弃后缀相同的查询。重放与评分分开运行，复核不读私有答案。合并对比会检查前后文件摘要，新旧结果不能串批。

## 开发对照结果

下表使用保留历史窗口的首批 v2 演练记录，同一批 15 道衍生题重复使用。三列成绩均按订单、位置、机制与证据联合命中计算。

| 调查来源 | 原结果 | 仅使用原证据 | 允许重放 | 新分支查询次数 |
| --- | ---: | ---: | ---: | ---: |
| 独立盲测 | 15/15 | 15/15 | 15/15 | 0 |
| 可解性规则对照 | 15/15 | 15/15 | 15/15 | 0 |
| 人为把最近尝试填入成功订单字段 | 6/15 | 15/15 | 15/15 | 0 |
| 人为固定最后一次查询为键映射 | 6/15 | 6/15 | 15/15 | 9 |

只用原证据时，无法证明未查的重试发生过，所以保留后面一组的九个未通过记录。重放后变好的原因包括补齐证据和使用了领域规则。分支由确定性策略执行，不是让原模型从中间状态恢复。对照来自已知扰动，不能代表真实模型错误分布。

## 第 787 阶段 · 改了一项却说改了两项

[TIMELINE 业务题](BUSINESS_TIMELINE.md)有两个标识，最近一次尝试付款和最近一次成功付款。实际项目中[下单流程会忽略清空返回的错误](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/checkoutservice/main.go#L244)。拒付、异步重试、采样与四次查询限制是本地演练的设定。判断查询是否合理时，参考 [τ²-bench 允许多条等效路径](https://github.com/sierra-research/tau2-bench/blob/main/docs/evaluation.md)、[AgentRx 的逐步证据](https://arxiv.org/pdf/2602.02475#page=5)和 [Who & When 的前缀替换](https://arxiv.org/pdf/2505.00212#page=3)，不按是否照抄参考查询顺序判错。

对 15 道契约衍生题分别构造可核对的提交。保持四次查询不变，仅反转引用顺序均保留。若再填错付款编号，旧复核器在 15/15 份中还将证据列为改动项。现在比较事件编号时忽略顺序，仍检查缺项和重复。15 份均只指出 `paid`。另有 15 个额外带一个参数的首次查询，先前被归为结果不可用。依据 [原始查询协议](../experiments/business/timeline.py)，现在发出前即可确认格式错误。合法查询确实缺结果时仍然弃权。

保留旧接口的 `check_submission`，它仅表示需要对照终稿。没有错的报告也能得到此状态。复查时应看有无实际差异、是否保留原稿。以上均为构造对照，未更改原判分。
