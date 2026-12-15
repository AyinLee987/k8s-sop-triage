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

每题有 1 到 3 笔更早的成功扣款、待查交易和 1 到 3 笔之后的成功扣款。待查交易前会有一次拒付，模拟用户改卡后重试。购物车仍有商品时还可能继续尝试支付。只有首次清空失败的流程可能异步重试清空，同一个订单不会为这种重试再次扣款。重试及拒付是离线情景设计，没有在真实 checkoutservice 上另跑这些交易。

## 调查与对照

单题最多四次只读查询，提交答案不计入查询数。每次输入一行 JSON。用 `op` 选择工具，`value` 填入刚观察到的匿名编号。错误调用也消耗次数。

| 工具 | 查询键 | 能查到的记录 |
| --- | --- | --- |
| `ledger` | 工单 session | 完整扣款尝试，包括拒付和投诉后的尝试 |
| `trace` | 扣款的 request | 下单读和可见的首次清空，初次清空记录可能缺失 |
| `activity` | 工单 session | 客户端操作和回读，`since` 及之后完整 |
| `capture` | 扣款的 request | 该下单链路首次清空的采集覆盖率 |
| `key` | 首次清空的事件 id | 实际访问的会话键 |
| `retries` | 首次清空的事件 id | 此次清空的完整重试状态与时点 |

下列配对试验固定同一随机布局。单测逐字节比较工单和可见数据，检查是否只有指定的观测来源发生变化。

| 两个可能的过程 | 可区分的观测 |
| --- | --- |
| 完整采集中漏调，与采样记录中看不到调用 | `capture` |
| 清错会话，与同键返回成功但仍见原商品 | `key` |
| 首次清空失败后未重试，与重试返回成功但仍见原商品 | `retries` |
| 商品一直在，与清空后正常重新加购 | `activity` |
| 采样时实际漏调，与清错键的调用恰好没有被采集 | 所有可见记录相同，须保留未定 |
| 一直未清空，与清空后加购的早期记录已经过期 | 所有可见记录相同，须保留未定 |

同键返回成功但仍有商品，只支持 `ack_without_effect`。没有存储级观测时不能进一步确定丢写或陈旧读取。若清空重试成功、空车回读成立且随后重新加购，归为 `retry_then_readded`。若成功重试发生在 `as_of` 之后，在投诉时仍按 `failed_write` 判断。正常、已恢复和未定结论统一填 `object: null`。

## 运行

在仓库根目录使用 Python 3.11+。下面的演示使用已有的实验导出，不连接集群、模型或外部付款系统。正式试验另选保密种子，在相同 Python 环境中重放。

```powershell
$lab = Join-Path $env:TEMP 'cart-lab-01'
$batch = Join-Path $env:TEMP 'timeline-01'
$attempts = Join-Path $env:TEMP 'timeline-attempts-01'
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
python -m pytest tests/test_business_timeline.py
$smoke = Join-Path $env:TEMP 'timeline-smoke-01'
python -c "import sys, pathlib; sys.path.insert(0, 'tests'); from test_business_timeline import drive; b,a=map(pathlib.Path, sys.argv[1:]); [drive(b,p.name,a) for p in (b/'tasks').iterdir()]" $batch $smoke
python -m experiments.business.timeline score --batch $batch --attempts $smoke --out "$batch/private/smoke.json"
```

验收规则根据所见情况分别查键映射 6 次、重试 6 次、覆盖率 3 次。15 题共 60 次查询。演示种子下，规则解满 15 题。保持其他字段不变，只把目标订单替换为最后一次尝试，联合命中降至 6 题。第四问固定查键映射且其他情况弃答，也只能完成 6 题。这些数字用于核验观测和评分协议，不能用来推断模型能力。
