# 同一会话多次下单的时间线调查

本组在 [v1 购物车多会话调查](BUSINESS_CHALLENGE.md) 之外单独生成。每道题只问一个会话，但用户在同一会话反复下单。工单携带投诉时点 `as_of`。排障者要分清当时最近一次扣款尝试和最近一次成功扣款，再判断后者的购物车状态。付款被拒不应清空购物车。投诉后才恢复，不能说明投诉时已经恢复。

## 数据边界

输入为 [购物车实验](BUSINESS_FAULTS.md) 的五条完整回放。构建器复用 v1 的源数据核验，输出到新目录，旧题和旧轨迹均保留。15 道衍生题共享这五条回放，换种子只能改变布局。它们应与原始回放、v1 变体放在同一个开发分组，不能当成独立检验数据。

| 数据 | 由来 |
| --- | --- |
| 读取、加购、成功扣款、首次清空的 RPC 状态与行数 | 原始回放中对应事件 |
| 重试失败、重试成功清空、重试返回成功但仍见商品 | 把失败的首次清空和另一条已观测的清空及其回读组合起来 |
| 拒付 | 人工模拟的 `Declined` 状态，保留购物车，不产生清空调用 |
| 同会话多笔交易、重试调度、截止时点、关联号、键映射、采样与保留窗口 | 人工构造，`tick` 只表示相对顺序，没有真实时长含义 |

每题有 1 到 3 笔更早的成功扣款，以及待查交易。待查交易前可能有一次拒付，模拟用户改卡后重试。购物车仍有商品时还可能继续尝试支付。只有首次清空失败的流程可能异步重试清空，同一个订单不会为这种重试再次扣款。重试及拒付是离线情景设计，没有在真实 checkoutservice 上另跑这些交易。

### 版本与时点

生成器保留 `version=cart-timeline-v2`。新工单、私有清单和汇总结果另标 `prompt_revision=3`。第二版起，所有对外工具只能查询 `tick <= as_of` 的记录。投诉后才发生的重试保存在私有答案的 `after_cutoff`，空的 `attempts` 只能说明投诉时还没有重试。

缺少 `prompt_revision` 的原始批次属于第一版提示。它的账本和用户操作含投诉后的记录，还可能包含更晚的成功重试。第一、二版的重试报告都没有记录首次清空的用户参数。即使重试成功，读到商品也可能是因为一直在清空另一个用户的购物车。旧版的四次查询无法排除这一点。

第三版把首次清空的请求参数加入重试报告，不加查询次数。原有 15 种设计与标签不变。`play` 和 `score` 仍使用各批次的原工单、原证据和原判分。自动复核遇到旧批次会保留原提交并记录 `legacy_evidence`，不补证据或重写旧结论。比较不同版本时应分别报告成绩。

### 并发边界

本组按既定顺序串接客户端操作，清空后读空再加购的判断仅在该范围内成立。实际并发时，晚返回的加购可能使用清空前的快照。另见[同一完成序列对应不同库存数量的本机对照](CART_RACE.md)。跨到该环境时，先核对请求、订单和购物车的商品件数，再检查同键缓存版本。

## 调查与对照

单题最多四次只读查询，提交答案不计入查询数。每次输入一行 JSON。用 `op` 选择工具，`value` 填入刚观察到的匿名编号。错误调用也消耗次数。

| 工具 | 查询键 | 能查到的记录 |
| --- | --- | --- |
| `ledger` | 工单 session | 截至投诉时的完整扣款尝试，包括拒付 |
| `trace` | 扣款的 request | 下单读和可见的首次清空，初次清空记录可能缺失 |
| `activity` | 工单 session | 客户端操作和回读，`since` 及之后完整 |
| `capture` | 扣款的 request | 该下单链路首次清空的采集覆盖率 |
| `key` | 首次清空的事件 id | checkoutservice 发出的 EmptyCart 请求参数 `req.UserId` 的匿名别名 |
| `retries` | 首次失败的清空事件 id | 顶层 `session` 记录首次清空的请求参数，`attempts` 列出截至投诉时复用该参数的每次重试及其状态与时点 |

[实验转发器](../experiments/business/overlay/fixture.go#L54-L69) 记录 GetCart 和 EmptyCart 的请求入参及 RPC 状态。转发器未检查存储层最终写到哪个键。原始题中[清空调用的发起者](../experiments/business/overlay/checkout.go)是 checkoutservice。`object` 按首次可证的服务责任边界划分。

- `checkoutservice` 应在成功扣款后用本次 GetCart 的用户参数调用 EmptyCart。完整采集下没有发起调用为 `missing_call`。首次成功查 `key`，首次失败查 `retries`。两者都以报告中的 `session` 对照 GetCart 的用户参数。传出参数不一致优先判 `wrong_key`，即使调用失败或后来重试。匿名证据不能还原用户身份。
- `cartservice` 负责处理清空请求及之后的回读。同键清空返回 `FailedPrecondition` 且截至当时未成功重试为 `failed_write`。同一用户参数返回成功后仍读到旧商品且已排除重新加购为 `ack_without_effect`，包括重试返回成功但未见效果。该标签不区分丢写、陈旧读取或其他内部原因。
- 正常、已恢复或信息不足时 `object` 为 `null`。正常空车为 `healthy`，空车后重新加购为 `readded`。若首次清空失败，重试成功且回读确认空车为 `retry_cleared`，确认后重新加购为 `retry_then_readded`。

例如，清空返回成功后，用户直接加购并读到一行商品。即使客户端历史覆盖完整，如果加购前没有读过空车，两种解释仍然成立。原商品可能一直存在，也可能曾被清空。此时答 `insufficient_evidence`。要确认重新加购，须依次看到清空成功、空车回读、加购成功和非空回读。若第三版重试报告缺用户参数，或用来证明恢复的回读本身失败，复核程序无法可靠生成新提交，会以 `abstain` 保留输入。这些退化输入只用于回归测试，不计入 15 题。

下列配对试验固定同一随机布局。单测逐字节比较工单和可见数据，检查是否只有指定的观测来源发生变化。

| 两个可能的过程 | 可区分的观测 |
| --- | --- |
| 完整采集中漏调，与采样记录中看不到调用 | `capture` |
| 传错用户参数，与同一参数返回成功但仍见原商品 | `key` |
| 首次清空失败后未重试，与重试返回成功但仍见原商品 | `retries` |
| 商品一直在，与清空后正常重新加购 | `activity` |
| 采样时实际漏调，与传错用户参数的调用恰好没有被采集 | 所有可见记录相同，须保留未定 |
| 一直未清空，与清空后加购的早期记录已经过期 | 所有可见记录相同，须保留未定 |
| 完全未重试，与投诉后才成功重试 | 公开证据相同，在投诉时均判清空失败 |

### 检查模板捷径

对每一种设计单独使用种子 0 到 63，各生成一份工单。下面是 64 个布局、15 种设计合计 960 次检查。数字用于复核生成器，独立数据源仍只有开头五笔回放。

| 可见的模式 | 初版提示 | 第二版和第三版提示（分别统计） |
| --- | ---: | ---: |
| 能见到投诉后的交易或操作 | 960 | 0 |
| 待查交易前一笔尝试是拒付 | 960 | 480 |
| 距投诉不超过 22 tick 的最后一次尝试中，有多少拒付 | 325 / 325 | 39 / 75 |
| 截止时点仅有一条客户操作可见时，有多少未定 | 128 / 128 | 102 / 159 |

初版所有工单中，投诉后的第一次购物车读取都显示空车，但投诉时只有 128 次为空。使用后续恢复作为早先的证据会产生误判。第二版统一按最后尝试到投诉的间隔抽样，变化历史保留起点和刷新次数，也覆盖只有一次活动仍可确定结果的对照。上述测试只排查已知捷径。

## 运行

在仓库根目录使用 Python 3.11+。下面的演示使用已有的实验导出，不连接集群、模型或外部付款系统。正式试验另选保密种子，在相同 Python 环境中重放。

```powershell
$lab = Join-Path $env:TEMP 'cart-lab-01'
$batch = Join-Path $env:TEMP 'timeline-r3-01'
$attempts = Join-Path $env:TEMP 'timeline-r3-attempts-01'
python -m experiments.business.timeline build $lab --seed 20261215 --out $batch
$id = (Get-ChildItem -LiteralPath "$batch/tasks" -Directory | Sort-Object Name | Select-Object -First 1).Name
python -m experiments.business.timeline play $id --batch $batch --attempts $attempts
```

`play` 由管理端启动。第一行返回工单、查询格式、提交字段和可选标签。只把 UTF-8 标准输入输出连接到被测程序。目录隔离由管理端保证，不能让排障者读写实验文件、源码、题目种子、其他题的轨迹或评分结果。每次尝试留一份独占创建的 JSONL 日志。

以下为交互格式，尖括号内容需按实际回复填写。最后一行仅示意字段和类型，引用列表应按工单填全。

```jsonl
{"op":"ledger","value":"<session>"}
{"op":"trace","value":"<成功扣款 request>"}
{"op":"activity","value":"<session>"}
{"op":"<本次所需的对照工具>","value":"<对应编号>"}
{"op":"submit","paid":"<成功扣款 request>","latest":"<最近尝试 request>","object":null,"mechanism":"insufficient_evidence","events":["<id>"]}
```

评分检查工单与观测库摘要，逐行重算所有工具返回，拒绝未见或遗漏的事件引用。需引用两次扣款事件（相同则去重）、成功订单的下单读、首次清空（若有）、相应对照报告、客户操作报告及最后一次有效回读。重新加购还须引用新加购前的空车回读和 AddItem。报告内嵌事件无需单列，最后一次回读及重新加购的两条证据除外。

```powershell
python -m experiments.business.timeline score --batch $batch --attempts $attempts --out "$batch/private/report.json"
```

全部题目计入分母。成功订单、最近尝试、位置、机制、证据选择五项全对才计 `joint`。答对机制也可能指错订单。`overclaim` 统计四道未定题的过度断言，`false_alarm` 统计四道正常或已恢复题的误报。重放核验不能防止有管理端写权限的人伪造整份轨迹。

## 无真值求解验收

测试中的 `solve(ticket)` 只接收工单和自己发起的查询回复。以下命令使用与 CLI 相同的 JSONL 交互协议，评分器最后才读取答案。

```powershell
python -m pytest tests/test_business_timeline.py tests/test_timeline_intervention.py
$smoke = Join-Path $env:TEMP 'timeline-r3-smoke-01'
python -c "import sys, pathlib; sys.path.insert(0, 'tests'); from test_business_timeline import drive; b,a=map(pathlib.Path, sys.argv[1:]); [drive(b,p.name,a) for p in (b/'tasks').iterdir()]" $batch $smoke
python -m experiments.business.timeline score --batch $batch --attempts $smoke --out "$batch/private/smoke.json"
```

验收规则根据所见情况分别查请求参数 6 次、重试 6 次、覆盖率 3 次。15 题共 60 次查询。演示种子下，规则解满 15 题。保持其他字段不变，只把目标订单替换为最后一次尝试，第二、三版提示联合命中均降至 8 题（初版 6 题）。第四问固定查请求参数且其他情况弃答，三个版本都只能完成 6 题。这些数字用于核验观测和评分协议，不能用来推断模型能力。
