# k8s-sop-triage

## 当前开发方向 · 排障轨迹自动纠错

[四个方向的结果与取舍](docs/HARNESS_CHECKPOINT.md)可在本地用 `python -B -I -S scripts/harness_checkpoint.py --check` 复算，不需要集群或模型。

[从失败轨迹学习一次修改](docs/HARNESS_TRANSFER.md#一分钟看完)记录了 Harness² 四种做法在本项目上的实验。现有方法仍会删掉真实次因，保留原 SOP。[交叉调用实测](docs/HARNESS_TRANSFER.md#第二十六轮结果)显示，能定位慢边也可能分不清网络与进程内等待。运行 `python -m scripts.cross_probe_eval` 可用公开数据核对 [Sol 的 27 个决策](docs/HARNESS_TRANSFER.md#第二十七轮结果)，无需模型和集群。

[先看一页结论](docs/DRIFT_FINDINGS.md)。24 份学习记录中，18 份能定位到最早有证据的问题。其中 16 份在草稿中就能定位，2 份需要等待回包。全程核实 41 个动作，含 40 次工具请求和 1 个终稿判断。[按调查和动作分别复算](docs/DECISION_DRIFT.md#第-879-阶段--最早一步与全程统计如何复算)。这些局部问题是否导致最终误诊，仍需单独验证。

**从一份告警看哪一步走偏。** 下面用[合成的前端发布调查](examples/incident.json)生成值班人看到的本地复核页。第 1 轮第 3 列把发布序号的注解键拆开了。第 2 轮只查到对象名称，第 3 轮才查到两个非空发布序号。只需 Python 标准库，不连接模型或集群。

~~~powershell
$out = Join-Path $env:TEMP ("incident-review-" + [guid]::NewGuid())
python -B -I -S scripts/trajectory_review.py examples/incident.json --out $out
Get-Content -Encoding utf8 (Join-Path $out 'local/overview.md')
~~~

实际启用 `--offline-review` 的告警接收器会在诊断结束后生成[单份复核首页](docs/TRAJECTORY_DRAFT.md#最早哪一轮能核对工具问题)。旧结果目录不覆盖。固定的 24 份学习记录中，能在首页工具段定位的调查从 11 份增至 18 份，另有 5 份能往前追 1 至 13 轮。后续查到了字段，也无法据此确认 Agent 主动纠错。

**先看最早一步。** 在项目根目录运行下面的 PowerShell 命令。只用 Python 标准库，读取[合成对话](examples/drift-first.json)。第一轮草稿能核实 #2 的标签列写错。等这批回包到齐，就能确认同时发出的 #1 也读错了地址。想只看第一轮发出前的草稿，在命令末尾加 `--through-turn 1`。

~~~powershell
Get-Content -Raw -Encoding utf8 examples/drift-first.json | python -B -I -S scripts/decision_drift.py --stdin --first-verified --verify
~~~

**只看刚结束的一批。** 将上面命令中的 `--first-verified` 换成 `--after-replies 1`。即使没有下一条模型回复，也能在本机核实[第一轮收齐回包后的两个问题](docs/DECISION_DRIFT.md#第-820-阶段--工具回包齐了还没有下一条模型回复怎么查)。

**逐批接入。** 每批工具回包收齐后，可把完整未压缩历史作为一行 JSON 发给本地常驻进程。默认只查本批。需要从完整历史找最早出问题的那一批时加 `with-first`。这条命令可直接运行，使用合成示例，去掉最后一条模型回答再核对。

~~~powershell
python -B -I -S -c "import json, pathlib; p=json.loads(pathlib.Path('examples/drift-first.json').read_bytes()); p['messages'].pop(); print(json.dumps(p))" |
  python -B -I -S scripts/dispatch_review.py --jsonl --verified-batch with-first |
  ConvertFrom-Json | ForEach-Object { $_.review.first_verified } | Format-Table -Wrap turn,issued,verified_by,note
~~~

结果保留 #1 的回包证据和 #2 的草稿证据。宿主只应提交截至当前的历史，不要在真实输入中删掉最后一条回包。[输入格式、失败处理和耗时](docs/DECISION_DRIFT.md#第-880-阶段--在本地进程逐批核实工具动作)。

**发出前就要核对时**，用 [`--jsonl --verified-step` 分时点读取结果](docs/DECISION_DRIFT.md#第-881-阶段--工具发出前先指出草稿问题)。同一轮的 #2 在草稿时就有依据，#1 要等回包。只传回包、希望看到整批问题时仍用 `--verified-batch`。

**用一条命令看前后两步。** 给 `--verified-step` 加上 `with-links` 即可在工具草稿阶段读取 [`review.links`](docs/DECISION_DRIFT.md#第-934-阶段--一条本地命令核对本轮与首错)。直接运行下面的合成示例，会显示第 1 轮 #1 的列路径问题和第 2 轮 #3 少查的两个字段。

~~~powershell
python -B -I -S -c "import json,pathlib; h=json.loads(pathlib.Path('examples/drift-table.json').read_bytes()); print(json.dumps(dict(h,phase='tools')))" |
  python -B -I -S scripts/dispatch_review.py --jsonl --verified-step with-links |
  ForEach-Object { ($_ | ConvertFrom-Json).review.links.note }
~~~

**后查能避开上一次的报错，原来想看的信息还在吗？** FL04-r3 的第 16 轮 #33 表格列路径有误。第 17 轮 #36 再查 Service，少了应用选择器和服务端口。[只读回放](docs/DECISION_DRIFT.md#第-930-阶段--在下一次选择中回指问题来源)能在 #36 发出前同时显示两个请求号和字段变化。宿主用 `observer.first_request_changes(history, selected, compacted=False)` 读取当前未压缩的已选草稿。只比较首批有具体改法的问题，不自动换工具或改写参数。

[版本后查示例](docs/DECISION_DRIFT.md#第-933-阶段--换用-jq-时提前指出原来要查的版本列)中，FL06-r2 第 3 轮 #6 把版本列路径写错，第 4 轮 #7 换用 jq。即使无法比较整张表，也能在 #7 发出前提示这条请求没选取 ReplicaSet 顶层发布序号。是否仍需要它，取决于当前任务。

如果后查只让 API 取 cart-blue，jq 又只保留 cart-green，结果会为空。可以用[第二个两轮示例](docs/DECISION_DRIFT.md#第-938-阶段--发出前指出同一请求点名冲突并拒绝不可能的版本行)在发出前查看这两个条件的冲突。

**交卷时再核对数字。** `with-checks` 保留工具阶段的 `links`，并在交卷时另给 `review.answer_checks`。先看 [format](docs/DECISION_DRIFT.md#第-939-阶段--逐轮接口标明终稿可读范围) 是否能读取报告，再看 [routes](docs/DECISION_DRIFT.md#第-940-阶段--提交前核对路由计数取自哪一步) 的数字对应哪一步。下面的合成例子会指出，报告中的 38 和 10 行在时间筛选后还有 29 和 7 行。要确定慢请求数，还需核实两次查询的样本、方法和实际耗时。

~~~powershell
python -B -I -S -c "import json,pathlib; print(json.dumps(json.loads(pathlib.Path('examples/drift-route-counts.json').read_bytes())))" |
  python -B -I -S scripts/dispatch_review.py --jsonl --verified-step with-checks |
  ForEach-Object { ($_ | ConvertFrom-Json).review.answer_checks.routes.fields.note }
~~~

接入已有 Holmes 观察器后，按需要读取以下结果。

| 什么时候读 | 需要知道什么 | 接口 |
| --- | --- | --- |
| 模型做完选择 | 截至本轮选择，最早能核实哪个动作出错 | [`observer.first_verified`](docs/DECISION_DRIFT.md#第-815-阶段--怎样直接拿到第一个已核实的动作) |
| 后查选好、尚未发出 | 首次再查同名 Pod 或同种资源时，是否改变了取证条件。会跳过[明确点名不同对象的查询](docs/DECISION_DRIFT.md#第-936-阶段--同类资源中按明确点名的对象分别追踪) | [`observer.first_request_changes`](docs/DECISION_DRIFT.md#第-930-阶段--在下一次选择中回指问题来源) |
| 本批回包收齐 | 加上刚回来的证据，整场最早的问题在哪 | [`observer.first_verified_after_replies`](docs/DECISION_DRIFT.md#第-830-阶段--工具已返回下一次模型选择还没发生能否读到全程首错) |
| 本批回包收齐 | 哪些日志页的文本命中数和时间筛选后行数会影响补取预算 | [`observer.log_limit_checks`](docs/DECISION_DRIFT.md#第-944-阶段--预算够不够显示这一次筛选的结果) |
| 独立邀请原作者自查时 | 自报位置、类别和[引用的回包](docs/DECISION_DRIFT.md#第-907-阶段--同时核对请求和它的回包)能否对上，本次是否带提示 | [`observer.begin_self_review`](docs/DECISION_DRIFT.md#第-906-阶段--自报走偏位置怎样和证据对照) |
| 下一次调用模型之前 | 仅为刚完成的这批生成带提示的输入副本 | [`observer.next_verified_input`](docs/DECISION_DRIFT.md#第-818-阶段--怎样让下一轮看到刚才哪一步有问题) |
| 最终答复已选定 | 启用 `check_answer=True` 后，看交卷格式和路由数字对应的查询 | [`observer.answer_checks`](docs/DECISION_DRIFT.md#第-941-阶段--选定答复后能否及时读取核对结果) |

模型提示默认关闭。[旧记录的可观察范围](docs/DECISION_DRIFT.md#第-833-阶段--能从旧记录里看出作者有没有主动指出首错吗)有限。18 份有首错的调查中，只有 2 份在回包后、交卷前的工具轮写过公开正文，无法据此计算主动认错率。

**用两轮合成对话复查。** 在项目根目录用 PowerShell 运行下面两条命令。只用 Python 标准库，输入是[仓库中的合成数据](examples/drift-table.json)，不连接集群或模型。

~~~powershell
Get-Content -Raw -Encoding utf8 examples/drift-table.json | python -B -I -S scripts/decision_drift.py --stdin --through-turn 1 --verify
Get-Content -Raw -Encoding utf8 examples/drift-table.json | python -B -I -S scripts/decision_drift.py --stdin --verify
~~~

第一条停在发出前。#1 的第 2、3 列写法有误，#2 的字段选择器缺少比较符。第二条再看工具返回和下一次草稿。两份回包顺序颠倒，#1 只报了第 2 列错误。#3 准备只查服务名，端口和选择器仍然没查到。

**没有报错也能提前发现。** [两行都显示空值的例子](examples/drift-metadata.json)中，第 1 轮 #1 第 2 列把带点的标签名拆开了。两行看起来都是空值。第 2 轮按完整键查，才看出一行缺标签，另一行有值。下面的命令停在第 1 轮发出前，检查器还看不到任何回包。

~~~powershell
Get-Content -Raw -Encoding utf8 examples/drift-metadata.json | python -B -I -S scripts/decision_drift.py --stdin --verify --through-turn 1
~~~

**工具查空时，先核对执行范围。** [这个例子](examples/drift-window.json)用固定版 Holmes 过滤同一批合成日志。查询第 500 至 830 毫秒时，工具只检查第 0 毫秒。文本条件已命中全部 3 行，撤掉它也查不到。这次扩窗能看到 3 行。若较新的日志占满页，扩窗也可能挤掉目标行。把下面的 1 改成 2 或 3，看每个时点能知道什么。

~~~powershell
Get-Content -Raw -Encoding utf8 examples/drift-window.json | python -B -I -S scripts/decision_drift.py --stdin --compare-windows --through-turn 1 --verify
~~~

**查到数据后，哪一步还需要复核？** 下面的[四轮合成对话](examples/drift-evidence.json)只用标准库。第 1 轮时间参数写错。第 2 轮改对后只查最后一行。第 3 轮解除行数上限。第 4 轮已有两个不同告警批次，报告仍写一次。遮住 #2 只会失去重复行说明，遮住 #3 才会失去复核依据。加上 `--through-turn 3` 时尚未看到终稿，不会出现计数提示。

~~~powershell
Get-Content -Raw -Encoding utf8 examples/drift-evidence.json | python -B -I -S scripts/decision_drift.py --stdin --trace-evidence --verify
~~~

如果有本机学习记录，用 `python -B -I -S scripts/decision_drift.py --run FL07-r2` 查看一次反复出现的地址读取错误。[逐步定位和后续补证](docs/DECISION_DRIFT.md)列出判断依据，默认不改动请求或回答。

想看一份原答如何被局部复核，可以运行 `python -B -I -S scripts/incident_review.py --run FL09-r2 --out .local/incident-review.html`。打开本地页面，对照监控摘要和同一请求的两行日志，判断拒卡是否应单列为下单失败。[复核选择与生成草案](docs/REDECISION.md#在本机复核一条次因)只用标准库，原答保持不变。页面含诊断原文，请勿提交。

已有 `incident.json` 时，按[单次复核说明](docs/TRAJECTORY_DRAFT.md#单次告警先看哪里)生成 `local/overview.md`。先看工具问题首次可见的轮次，再看后续补查还有哪些字段缺少证据。全过程不调用模型或集群。

[开发进展与复现指南](docs/ITERATION.md) 汇总了 HolmesGPT 离线复核、业务故障实验和监控验证。想先看一次完整的纠错过程，可以在仓库根目录运行以下两条命令。只用 Python 3.11+ 标准库，输出路径需尚不存在。

~~~powershell
python -m experiments.business.demo cart-demo-01
python -m experiments.business.report cart-demo-01 cart-review.html
~~~

打开 cart-review.html。选同一张工单，比较只用原证据和重查一次的结果。演示使用合成订单和刻意设置的错误。真实 HolmesGPT 历史实验仍沿用原有评分。

要亲自选下一步，可以用 `python -m experiments.business.cart_segments_report --out cart-times.html` 生成[加购耗时回放](docs/CART_SEGMENTS.md#亲自选下一步)。打开后只剩一次查询机会。先查缓存写，再比较原路线，看看第二次查询对结论的影响。

想直接比较服务定位、worker 启动错误和 Redis 认证误判，在已安装项目依赖的仓库根运行 `python -B -I scripts/sop_review_demo.py --out sop-review.html`，再打开生成的文件。八个场景全程离线。先对比第 1、2 项的报障路径，再看第 8 项中额外一次读取能否改变结论。

- [代码 SOP 的四种可选复核](docs/SOP_EVIDENCE.md#如何选用代码-sop-复核)可分别检查 worker 启动错误、Redis 认证反证、额外一次日志补查和 Service/api 路由。用 `python -B -I tests/sop_policy_replay.py` 离线核对八组结果，无需模型密钥。
- [自排障复核清单](docs/DISPATCH_REVIEW.md#在不读评分的情况下先复核哪几份)可用 `python -B -I -S scripts/decision_previews.py --learn` 直接查看。默认从 24 份本地学习调查中列出 7 份，标明首个工具草稿和答复预览的位置。只看答复可加 `--scope answer`，不调用模型或读取评分。
- [配送报价的复核过程](docs/CART_QUOTE.md#排障尚未结束时如何提示) 可以用 `python -B -I -S scripts/quote_coach_replay.py` 查看三遍调查的发出序号、归档序号和每轮能看到的证据。配置相同，新旧连接接收端仍可能不同。
- [本地日志交接页](docs/LOG_HANDOFF.md#按服务或报告位置查阅) 可以用 `python -B -I -S scripts/log_handoff_view.py --out local/log-browse.html` 生成。按服务、报告条目和实际展示行数找回要复查的调用。两项都从本地 FL 学习记录读取，无需 API。
- [日志查询失败回放](docs/DISPATCH_REVIEW.md#按处理方式查看失败调用)覆盖 63 份开发记录。用 `python -B -I -S tests/log_dispatch_report.py --out log-dispatch.html` 区分直接草稿和需要确认的改动。另可[逐页核对筛选和显示上限](docs/LOG_HANDOFF.md#按处理顺序查看日志行数)，查看哪些条件实际移除了行。
- [工具发出前的批次检查](docs/DISPATCH_REVIEW.md) 可直接用 `python -B -I -S scripts/dispatch_review.py --run FL04-r3 --turn 17` 查看当轮为何不宜直接删列。用 `--learn` 替换运行编号和轮次，可一并检查学习集中的日志重试和 EndpointSlice 请求。
- [排障时的工具纠错提示](docs/TOOL_COACH.md#在学习批次中启用纠错提示) 提供无需 API 的合成自检。仅 V4 学习题可显式开启，默认关闭。
- [购物车日志补查](docs/CART_REPLAN.md#在现有复盘中查看补查建议) 可在复盘命令中加上 `--cart-followup`，打开 `local/cart_preflight.md` 核对哪些行能按原时间窗补查，各服务还需要几次读取。`local/cart_decisions.md` 保留原轨迹后来取得的证据。对已选定的服务，可继续[核对 Service 与切片端口](docs/ENDPOINT_EVIDENCE.md#只用当轮消息决定要补哪份配置)。
- [按原调用核对日志行](docs/LOG_HANDOFF.md#从原调用定位到日志行) 可在本地复核时加上 `--log-guide`，从 `local/log_guide.md` 查同一请求的前端错误和 5xx 完成行，单行线索另列。
- [回到字段变化的那一轮](docs/TRAJECTORY_TIMELINE.md#回到字段变化的那一轮) 在本地时间线命令加 `--endpoint-progress`，按报错和回包逐页核对当时缺哪些字段。
- [按目标核对重复的 EndpointSlice 错误](docs/TOOL_LOCALIZATION.md#直接打开按目标归并的清单) 可在复核命令中加上 `--tool-checks`，打开 `local/endpoint_groups.md` 查看哪些报错共用一份回包、仍缺地址还是端口。
- [真实学习轨迹复核](docs/TRAJECTORY_REVIEW.md) 解释如何核对工具参数和证据，以及哪些结论不应自动修改。
- [运行用量](docs/TRAJECTORY_COST.md) 和[批次恢复](docs/BATCH_RECOVERY.md) 解释缓存、共享次数上限与失败重试。
- [购物车](docs/BUSINESS_FAULTS.md) 和[订单对账](docs/BUSINESS_AMOUNT.md) 解释怎样复现 HTTP 200 下的业务错误。

## 早期研究问题

**核心问题（来自 11/5 面试官的真实痛点）**：把 bad case 复盘出来的"经验"直接写进 SOP / skill，会不会让原来能查对的场景反而查错（过拟合）？加得越多越严重吗？

**配套问题**：确定的排查步骤写成代码，和让模型读着 SOP 自己执行相比，哪个更准、更快、更省？现象出在 A、根因在 B 的跨组件故障里，谁更容易"停在症状层"？

两部分共用同一套环境、场景、工具和评分。结果可能是取舍，而不是全面更好，两种结论都写进报告。

## 核心实验：bad case 过拟合剂量实验（`triage/experiments/overfit.py`）

- **经验条目库**（`experiments/badcases.yaml`，40 条）：模仿真实复盘写法，分六类：准确的窄经验、触发条件过宽的经验（最像真实过拟合）、让结论停在最先报错组件的经验、让模型跳过取证的经验、与真实原因矛盾的经验、与本系统无关的经验。条目的来源是开发集场景或通用经验，不包含保留测试集的答案；但"矛盾"类条目会和部分场景（包括保留测试集）的真实原因相冲突，这是有意设计的干扰。分析时可以用 `--kinds` 按类别单独跑，区分"条目变多本身的影响"和"错误经验的影响"。
- **剂量**：往 SOP 末尾追加 0 / 5 / 10 / 20 / 40 条，也就是"写进 skill"。剂量是嵌套的（10 条包含前 5 条），各类条目交错排列。
- **指标**：回归集（开发集场景，也就是经验来源的场景）正确率、泛化集（保留测试集）正确率、"停在症状层"次数、token 成本，以及"剂量 0 时每次都对、加经验后出错"的回退明细。
- [回退配对规则](docs/SOP_EVIDENCE.md#什么时候能说追加经验后出现回退)要求同一实验和配置的零剂量基线及对应重复。中途停止或轮次不全时会标出无法判断的组数。
- **判断复现**：回归集正确率随剂量增加稳定下降，并且在多次重复里都出现。

```bash
python -I -B tests/sop_overfit_cost_replay.py                          # 完全离线检查费用停止和清理
python -m triage.experiments.overfit show --dose 10                     # 看追加了什么
python -m triage.experiments.overfit run --backend fake --doses 0,10,40 --reps 2   # 试点：真实模型 + 假集群
python -m triage.experiments.overfit run --backend fake --kinds specific           # 消融：只加准确经验
python -m triage.experiments.overfit run --backend real ...                        # 新电脑上用真集群
```

**费用控制**　`overfit run` 的两个后端默认都使用真实模型。每次启动共用一份费用估算，`--max-cost 0` 不启动实验。阈值是每次请求前的停止条件，最后一次请求可能超出阈值。用量缺失时停止，不自动重试。对照与费用文件见[剂量实验的请求计费](docs/SOP_EVIDENCE.md#剂量实验何时停止模型请求)。

试点复现成功后，下一步比较三种吸收 bad case 的方式：写进提示词、存进案例库按需检索、写成代码分支。

## 三组对照

三组共用同一套 SOP（`sop/` 目录：总则、通用 Pod 步骤、api、worker、redis 五份，互相引用，按文件名顺序拼接；总则写明组件依赖关系和跳转原则："现象所在的组件不一定是根因所在"）和同一个只读工具层（`triage/tools.py`），区别只在"谁来决定下一步"。

| 配置 | 代码 | 执行方式 |
| --- | --- | --- |
| `rule` 规则基线 | `triage/agents/rule_baseline.py` | 按 SOP 确定性采集，再用固定规则判断；不调用模型 |
| `text` 文本 SOP 加 LLM | `triage/agents/text_sop.py` | 模型读 SOP，自己选择并调用工具，最后提交诊断 |
| `code` 代码 SOP 加 LLM | `triage/agents/code_sop.py` | 代码执行 SOP 步骤并行采集证据；模型只在三个判断点出场；没有匹配分支时进入有预算上限的自由排查 |

`rule` 和 `code` 的采集逻辑都在 `triage/agents/sop_steps.py`，两组拿到的证据完全一样。

## 场景（`scenarios/scenarios.yaml`）

被注入故障的业务是 `tiktok-k8s-lab`（api 2 副本、worker 1 副本、redis StatefulSet）。

v2 的 16 个场景都取材于公开基准的故障库（ITBench、AIOpsLab、SREGym、k8s-ai-bench）和真实事故（k8s.af、GitHub issue、工程博客），再逐条对照业务代码确认能复现。每个场景的出处、选型理由，以及调研过但没选的候选，都写在 [`scenarios/CATALOG.md`](scenarios/CATALOG.md)。v1 的手写场景归档在 `scenarios/archive/`。

| 场景 | 集合 | 现象 → 根因 |
| --- | --- | --- |
| R01 | dev | 提交 503 但 Pod 全 Ready → Redis 数据涨满 maxmemory（上限没改） |
| R02 | dev | 事件一直 queued → worker 被缩到 0 |
| R03 | dev | worker 重启后连不上 Redis → 有人运行时 `CONFIG SET requirepass` |
| R04 | dev | api 全不 Ready、Redis 却 Ready → Service redis 的 targetPort 错 |
| R05 | dev | worker 一直重启 → 内存 limit 过低 |
| R06 | dev | api 发布卡住 → 镜像标签不存在 |
| R07 | dev | 无故障（负对照） |
| R08 | dev | api 全不 Ready、worker 停止 → redis 被缩到 0 |
| R09 | dev | Redis 重启后起不来 → Secret 的键被改名，卷挂载失败 |
| R10 | holdout | 事件一直 queued → worker 跑成了 api 的入口，不在消费 |
| R11 | holdout | 事件一直 queued → ConfigMap 改了只有 worker 用上新值（配置漂移） |
| R12 | holdout | api 发布卡住、老 Pod 正常 → Secret 只轮换了一半 |
| R13 | holdout | Redis 例行重启后 api 全部重启 → api 存活探针依赖 Redis |
| R14 | holdout | Redis 重启后数据全没 → 数据卷挂错路径（故意保留的 SOP 盲区） |
| R15 | holdout | 提交间歇 503 → Redis 的 CPU limit 过低被限流 |
| R16 | holdout | 别的命名空间报错 → 没有权限（权限边界） |

其中 10 个是跨组件或"触发点不是根因"的场景。标了 `validated: false` 的 7 个，注入效果要在真集群上用 `smoke` 确认。

跨组件场景的评分会单独标出"停在症状层"：诊断器把根因写成了最先出现现象的组件（例如 api），而不是真正的根因（例如 redis）。

### 参数化生成的场景（`scenarios/templates.yaml`）

一个模板对应一种故障机制，每组参数展开成一个场景，目前从 9 个模板生成 26 个场景。参数只改位置和取值（比如换一个环境变量、换一个工作负载、换一个取值），不改机制。

| 机制 | 集合 | 生成数 | 例子 |
| --- | --- | --- | --- |
| invalid_config_value | dev | 6 | worker 的 READ_BLOCK_MS 超过 Redis 超时；api 的 REDIS_PORT=abc |
| image_unavailable | dev | 4 | api 镜像 v2-rc1 / latest；worker 镜像 v1.1 |
| dependency_unreachable | dev | 3 | worker 的 REDIS_PORT=6380；api 的 REDIS_HOST 写错导致不 Ready |
| memory_limit_too_low | dev | 2 | worker 24Mi；api 32Mi |
| wrong_command | holdout | 3 | 可执行文件不存在（容器根本起不来，没有日志）；uvicorn 入口写错 |
| probe_misconfigured | holdout | 3 | 存活探针路径或端口写错；就绪探针路径写错 |
| dependency_auth_failed | holdout | 2 | worker 密码为空；api 密码写错导致不 Ready |
| service_misconfigured | dev | 3 | api Service 的 selector / targetPort 写错；redis Service 的 selector 被改成 redis-master |

- 生成的场景继承模板的集合划分。测试会检查：把手写和生成的场景合在一起，同一种机制也只出现在一个集合里。
- 同一句症状对应多种机制。例如"worker 一直在重启"对应 3 种以上原因，"api 发布后新 Pod 一直不 Ready"对应依赖地址错、密码错、就绪探针写错三种。
- `python -m triage.generator` 列出所有生成的场景；`--dump` 输出完整规格。
- 生成的注入能不能真正产生故障，要在真集群上用 `smoke` 验证。没生效会记为环境失败，不会算成诊断错误。最没把握的是两个内存限制场景（能不能真的触发 OOMKilled）和 `REDIS_PORT=6380`（报连接被拒还是超时）。

### 划分规则

- 按故障机制划分：同一种机制只出现在一个集合里。`dev` 用于开发和回归；`holdout` 要等 SOP、提示词、代码都定稿后，才用 `--finalize` 跑一次。
- 诊断器只拿到症状文本、默认命名空间和只读工具。场景 ID、注入方式和答案只有执行器和评分器能读；`tests/test_harness.py` 会检查 Agent 代码有没有引用它们。
- 每个场景重复 3 次只用来看结果稳不稳。报告按场景列"成功次数 / 有效次数"，不把 3 次运行当成 3 个独立样本。

## 执行约束

- 每轮六步：验证健康 → 注入 → 确认生效 → 诊断 → 评分 → 复位并确认恢复。串行执行。复位失败就停止整批运行，避免污染后面的结果。
- 诊断器用 `k8s/rbac-diag.yaml` 里的 ServiceAccount，只有 get / list / watch 权限，不能读 Secret。注入和复位用管理员凭据。
- 每次调用有单独的超时，整次诊断有总截止时间，超时的 kubectl 子进程会被直接终止。工具和模型调用都有次数上限；连续发出参数完全相同的调用会被当作"没有进展"，超过阈值就停止。
- 事件按注入时间过滤，上一轮留下的事件不会混进本轮。
- 环境失败（故障没生效、复位失败）单独记录、单独公开，不计入诊断准确率。

## 已在离线环境验证的部分

`pytest` 共 91 个测试，用假集群（`tests/fake_cluster.py`）和按脚本回复的假模型跑通了全流程：

- 规则基线在 16 个场景里答对 14 个。R16（无权限）答成"无故障"、R14（SOP 盲区）答成"无法确定"，符合预期。注意：假集群的证据很干净，规则在这里接近满分不代表真集群上也是；真集群上的噪声和间歇性现象（R03、R13、R15）才是检验点。
- 文本 SOP 的工具循环；代码 SOP 在匹配到分支时只调用一次模型；没有匹配分支时进入自由排查（R14、R16）；全部健康时把"与基线的对照"交给模型判断（R11）。
- 预算耗尽、重复调用、截止时间；评分器把对象定位和原因判断分开打分；执行器的阶段顺序和环境失败处理。
- 生成场景的结构、划分纯度、症状不泄漏答案、JSON patch 合法；规则基线在"容器起不来""依赖故障导致不 Ready""就绪探针写错"三类新分支上答对。
- 完整实验循环（`run_matrix`）：记录写入、评分、报告；故障没生效会记为环境失败并照常复位；复位失败或开始前环境不健康会立即停止。
- 跨组件场景：规则基线和代码 SOP 都会按跳转原则先查客户端覆盖、再查 Redis；"停在症状层"会被单独标出；ConfigMap 可读、Secret 不可读。
- 过拟合剂量实验：条目嵌套与混合、追加内容确实进入提示词、能检测出"剂量 0 对、加经验后错"的回退。
- 真实模型试跑脚本的流程（模型用假的代替）；模型不支持工具调用时会提前停下。工具层在每个故障状态下都经得起 16 种异常参数（不存在的资源、错误的类型、未知工具、多余参数），不会崩。

**还没在真集群上验证**：注入的故障能不能稳定生效、复位是否干净、真实模型的表现、内存峰值。这些是机器到了之后第 1 周要做的事。

## 现在就能在 Windows 笔记本上做的

在项目目录打开 PowerShell（如果提示禁止运行脚本，先执行 `Set-ExecutionPolicy -Scope Process Bypass`）：

```powershell
.\scripts\Run-LocalChecks.ps1 -Stage Setup      # 建虚拟环境、装依赖，生成 .env
#   打开 .env，填 LLM_API_KEY
.\scripts\Run-LocalChecks.ps1 -Stage Test       # 离线测试，应全部通过
.\scripts\Run-LocalChecks.ps1 -Stage DryRun     # 真实模型 + 假集群试跑，预计 1 美元以内，脚本到 2 美元会自动停
.\scripts\Run-LocalChecks.ps1 -Stage Overfit    # 过拟合试点：剂量 0/10/40 各 2 次，预计 2–4 美元，上限 5 美元
```

故障注入的冒烟测试要用到你原来的 `tiktok-k8s-lab` 集群：

```powershell
# 在 tiktok-k8s-lab 目录：确认 Docker Desktop 已启动，然后部署业务（原项目的脚本）
.\scripts\Deploy.ps1
# 回到本项目目录
.\scripts\Run-LocalChecks.ps1 -Stage DiagCreds  # 生成诊断器只读凭据
.\scripts\Run-LocalChecks.ps1 -Stage CheckEnv   # 环境健康，且诊断器确实只读
.\scripts\Run-LocalChecks.ps1 -Stage Smoke      # 默认 R06,R02,R07 各 3 轮；-Scenario R05 -Rounds 2 可以单测 OOM
```

冒烟测试会真的修改并重启 api、worker，每轮结束都会复位并确认恢复。复位失败会立即停止，并打印卡在哪一步。

试跑用的是假集群，结果只用来检查提示词和流程能不能跑通，不能当作实验结果写进报告。

## 机器到了之后（Ubuntu）

```bash
# 0. 依赖：Docker Engine（官方仓库）、kind、kubectl、Python 3.12
sudo usermod -aG docker $USER   # 重新登录后生效

# 1. 部署业务环境（把 tiktok-k8s-lab 拷到新机器）
bash scripts/setup_lab_linux.sh ~/tiktok-k8s-lab

# 2. 本项目
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env            # 填 LAB_K8S_DIR、LLM_API_KEY
python scripts/make_diag_kubeconfig.py
python -m triage.runner check-env

# 3. 第 1 周检查点：不跑 Agent，只验证"健康—注入—确认—复位"能稳定重复
python -m triage.runner smoke --scenario R06,R02,R07 --rounds 3
#    再逐个验证 validated=false 的场景：R01,R03,R05,R09,R13,R14,R15
#    同时另开一个终端记录资源峰值：docker stats --no-stream ；df -h

# 4. 开发集对照（检查点通过后）
python -m triage.runner run --split dev --arms rule --reps 1        # 先只跑规则基线，不花钱
python -m triage.runner run --split dev --arms rule,text,code --reps 3
python -m triage.runner report results/<文件>.jsonl

# 4b. 加上生成的场景：先 smoke 每个模板的第一个变体，确认注入可靠
python -m triage.runner smoke --scenario G-env_invalid-01,G-memory_limit-01,G-dependency_address-02 --rounds 2
python -m triage.runner run --split dev --source all --arms rule,text,code --reps 3
#    场景多时可以先每个模板只取 1 个：--max-per-template 1

# 5. 定稿后才跑保留测试集，只跑一次
python -m triage.runner run --split holdout --finalize
```

每条结果记录在 `results/*.jsonl`，内容包括：诊断、评分、墙钟时间、工具和模型调用次数、重复调用次数、token、费用、完整执行轨迹，以及 SOP、场景、代码文件的哈希（用来固定版本）。

## 目录

```
sop/                       三组共用的 SOP（总则 + 通用 Pod 步骤 + api / worker / redis，互相引用）
scenarios/scenarios.yaml   16 个场景，取材于基准故障库和真实事故（只有执行器和评分器读取）
scenarios/CATALOG.md       每个场景的出处、选型理由、没选的候选
experiments/badcases.yaml  40 条 bad case 经验条目（过拟合剂量实验用）
triage/experiments/        过拟合剂量实验
scenarios/templates.yaml   9 个参数化故障模板，展开成 26 个场景
triage/generator.py        模板展开与校验
triage/tools.py            只读工具层（预算、去重、超时、轨迹）
triage/agents/             三组对照
triage/lifecycle.py        注入、确认、复位、健康检查（管理员凭据）
triage/grader.py           评分
triage/runner.py           命令行
triage/report.py           结果汇总
k8s/rbac-diag.yaml         诊断器只读权限
k8s/restricted-ns.yaml     R16 用的无权限命名空间
scripts/                   Ubuntu 部署脚本、诊断器 kubeconfig 生成、真实模型试跑、Windows 分阶段脚本
tests/                     离线测试（假集群 + 假模型）
```
