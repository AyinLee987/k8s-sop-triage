# 从购物车回放到多会话调查

这是 [购物车实验](BUSINESS_FAULTS.md) 的离线开发集。它用五笔已验收的原始流程构造 15 道调查题。考察三个问题：能否找对订单、能否区分清空后重新加购与清空无效、能否在证据不足时停止归因。

**这批数据只有五种原始流程。** 重排或换种子仍然共享相同的故障机制，不能据此扩大独立样本数。不要将同源变体拆到学习集和检验集两侧。

## 数据由来

构建器读取 `lab verify` 导出的五个任务和私有清单，核对上游版本、题目映射、页面检查、RPC 次序、会话关系和返回值。原始导出没有保存 HTTP 原文，离线验收无法独立证明线上状态。

每题将目标会话和三个其他会话按相对顺序交错。其中至少有一个其他用户发生清空失败，另有一个用户成功清空后又正常购物。所有 RPC 的方法、状态、商品行数来自原始回放。以下字段和事件为人工构造。

- `tick` 仅表示事件顺序，不能据此估计毫秒延迟。会话键、请求关联号、各事件的匿名编号及采集覆盖率都是生成的。下单时 `request` 相同，但清空调用可能传错 `session`。
- 在下单前后重放同状态下的读请求，模拟刷新页面。每条会话有 11 到 14 条可见事件，长度和固定数组下标都不能代表某种故障。
- 重新加购用健康记录中的空车回读，接上同一健康记录的加购和回读，模拟用户继续浏览。没有在真实服务上执行这一笔额外下单。
- 只有清空调用可能出现采样缺口。其他 RPC 完整。私有清单记录每个事件源自原始第几条、是否为重复读取或重组，以及各会话使用的采样方式。

| 调查条件 | 题数 | 期望判断 |
| --- | ---: | --- |
| 完整采集 | 6 | 原始五个流程，另加清空后重新加购 |
| 采样但仍能看到清空调用 | 5 | 使用可见的会话键、状态和回读，不因采样一律判未定 |
| 采样且无清空记录 | 4 | 用户的商品仍在，漏调、错键、调用失败、应答成功却未生效都与证据相容。位置填 null，机制填 insufficient_evidence |

最后四个场景在相同的随机布局下可产生完全相同的工单和可见数据，单测逐字节检查此条件。评分只要求报告可观测事实。清空 RPC 返回错误无法定位到具体存储故障，返回成功后仍有商品也不能证明一定发生了丢写。

## 管理端操作

在仓库根目录执行。以下假定已有 `lab verify` 的离线导出，不需要集群、Go、.NET、模型或网络。先使用演示种子验证流程，正式运行另选保密种子，在相同 Python 版本下重放。

```powershell
$lab = Join-Path $env:TEMP 'cart-lab-01'
$suite = Join-Path $env:TEMP 'cart-investigation-01'
$attempts = Join-Path $env:TEMP 'cart-attempts-01'
python -m experiments.business.challenge build $lab --seed 20261215 --out $suite
$ticket = (Get-ChildItem -LiteralPath "$suite/tasks" -Directory | Sort-Object Name | Select-Object -First 1).Name
python -m experiments.business.challenge play $ticket --batch $suite --attempts $attempts
```

`play` 在管理端运行。只给诊断者接一条 UTF-8 标准输入输出通道。不要让其读取实验目录、命令行、源码、文件系统或其他题的轨迹。私有清单和评分器留在管理端。程序不会启动远程服务，不会自动建立文件系统隔离，也不会把评分反馈到会话中。

第一行是工单。每次输入一行 JSON，等待一行回复。示例中的尖括号替换成上一条回复里的真实值。按方法查找会返回多个会话的记录。

```jsonl
{"op":"method","value":"cartservice.EmptyCart"}
{"op":"session","value":"<工单中的 session>"}
{"op":"request","value":"<下单时 GetCart 的 request>"}
{"op":"coverage","value":"<同一个 request>"}
```

按工单要求选取证据，最后提交一行。例如，只有证据支持正常时才提交类似下面的回答。

```json
{"op":"submit","object":null,"mechanism":"healthy","events":["<下单读>","<扣款>","<清空>","<最终读>"]}
```

每题最多五次查询，非法调用也占用次数。提交不消耗查询次数。同一目录中的题目轨迹采用独占创建，提前退出也保留已发生的查询。另一次实验应使用新目录。在管理端汇总成绩，报告路径必须尚不存在。

```powershell
python -m experiments.business.challenge score --batch $suite --attempts $attempts --out "$suite/private/report.json"
```

所有题都计入分母。未开始、提前退出、超限、格式不符分别可通过 `missing`、`valid` 和私有轨迹核对。评分器检查工单与观测库的摘要，并从轨迹重新计算每次工具返回。不得让被测 Agent 直接写入轨迹文件，重放检查并非签名认证。

## 分数和验证

位置、机制、证据选择分别记分，三项都对才算 `joint`。证据必须来自实际查询，严格对应工单要求。用调用缺失作依据时还要求按请求查询，并引用对应覆盖率。证据选择得分只说明取到了相应事件，仍可能错误解读。另计四道缺口题中的过度断言 `overclaim`，以及四道正常题中的误报 `false_alarm`。

以下命令用相同的查询通道做可解性验收。测试基线只读工单和工具回复，不读取答案。它按题目契约写成，成绩不代表 HolmesGPT 或 Codex 的诊断能力。

```powershell
python -m pytest tests/test_business_challenge.py
$smoke = Join-Path $env:TEMP 'cart-policy-smoke-01'
python -c "import sys, pathlib; sys.path.insert(0, 'tests'); from test_business_challenge import run_ticket; b,a=map(pathlib.Path, sys.argv[1:]); [run_ticket(b,p.name,a) for p in (b/'tasks').iterdir()]" $suite $smoke
python -m experiments.business.challenge score --batch $suite --attempts $smoke --out "$suite/private/smoke.json"
```

正常验收应得到 15 题、35 次查询、15 次联合命中。现有规则基线已经能完成这套封闭任务，后续更适合用它测查证、误报和纠错，而非单独用于衡量开放式根因定位能力。
