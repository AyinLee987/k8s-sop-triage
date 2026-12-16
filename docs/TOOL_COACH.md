# 工具回包刚到时能给哪些建议

FL04-r3 第 17 轮准备继续排查时，已看到服务表格的列下标报错。此时可以建议保留端口和选择器并修正路径。到第 18 轮才知道后来那张表有 12 行却少了两列，且另一条地址查询又报错了。此时原调查马上要交卷。最后一条建议能否得到补查，还取决于是否允许再发一次请求。

## 两种时间点

| 处理 | 输入 | 24 份 FL 记录的结果 |
| --- | --- | --- |
| [当时建议](../triage/tool_coach.py) | 本轮模型发言之前的消息 | 15 次预览，5 次人工核对 |
| [事后清单](TOOL_LOCALIZATION.md#在私有复核包中跟进工具错误) | 已结束的调查、存档、补查结果 | 13 次预览，5 次人工核对，2 次核实目标 |

原来有两次修正参数后来逐项出现在同工具请求中。FL05-r1 的 #30 对 #31、FL10-r2 的 #33 对 #34。只有收到后查回复并另行核对才能说看到了什么。这里的参数一致不能证明建议被采纳，原调查从未收到这些新增提示。

475 个模型决策点中有 19 个能给建议，涉及 11 份调查。FL09-r2 第 3 轮同时有两个选择器错误，保留两项。20 条建议中一条在最后决策点第一次可见。对照[事后定位](TOOL_LOCALIZATION.md)的类型、请求号和两种轮次，20 条均吻合。两种方法共用部分证据校验和修改规则，结果只能说明这批提示在当时已具备所需信息。它们无法说明准确率、首个因果错误、建议能否执行或对判分的影响。

## 在下一次决策前调用

~~~python
from triage import tool_coach

# messages 只包含此刻已经可见的对话，尚无即将生成的助手消息。
for suggestion in tool_coach.advise(messages):
    print(suggestion.summary["issued"], tool_coach.describe(suggestion))
~~~

在新决策之前、收齐本次需要的工具回复后调用一次。没有这个时点的消息就不要用完整存档替代。每次检查末尾连续到达的工具消息。旧请求的回包刚到也会参与，同轮其他回复不能替它作证。空结果只表示未产生受支持的提示。

- `issued` 是按助手发出顺序累计的序号，从 1 开始。`turn` 表示原请求轮次，`visible_from` 表示第一次能看到回复的模型轮次。
- 只识别范围和目标可核对的 Boutique 查询。支持日志请求缺引号或缺值、表格列错误、选择器错误、EndpointSlice 地址及端口访问错误，以及有明确编译诊断的 jq 语法错误。缺值不代填，权限错误不推定原因，空表不作故障结论。
- 预览的 `params` 只供进程内人工核查，可能含原始私有内容。不要打印、整体序列化或直接执行。未检查所有重复请求、剩余成本和新快照中的对象。输出不属于故障证据。
- 没有改动 Holmes 的请求、回复、提示词或工具权限。此接口尚未接入运行中的调查。事后复核时请使用[复核包](TOOL_LOCALIZATION.md#在私有复核包中跟进工具错误)。

## 为什么同一调用会有两个号

回放脚本先逐轮固定提示，再把请求按唯一的调用 ID 映射到存档中的位置 `call`，只输出两种数字编号。在 898 次调用里，492 次在两种顺序中的位置不同，其中 136 次直接按位置匹配会连工具名都对不上。本批错位都在同一轮内部，20 条提示中 8 条涉及错位。比如 FL04-r3 第 35 个发出的请求对应归档 #36。直接取归档 #35 就会误读成后续表格。

运行下列命令复现。输出限本地使用，不含原始工具参数、调用 ID、消息、报告或分数。指定一个全新的输出路径。

~~~powershell
python -B -I -S scripts/tool_coach_replay.py --out ./tool-coach.json
python -m pytest -q tests/test_tool_coach_query.py tests/test_tool_coach_log.py tests/test_tool_coach_replay.py
~~~

[回放脚本](../scripts/tool_coach_replay.py)只读取既有 24 份学习记录。报告弃权但工具历史可核验的记录使用[工具附表](TOOL_LOCALIZATION.md#报告弃权后还可以核对哪些工具记录)。`same_request` 仅列提示可见后参数完整匹配的同工具请求。`also_localized` 供对照当时和事后的结果，存档与可见消息不一致时保留分歧。`reference_only` 另列事后才检出的调用。身份映射不唯一、历史压缩或不完整时停止导出。

## 原始回复和提示能否分开保存

以缺引号的日志请求为例，Holmes 在参数解析失败后把空对象交给日志工具，回复里没有参数回显。Kubernetes 查询则可能有参数回显、外层状态成功、正文中带错误。两类提示都应当能单独拿掉，保留模型当时看到的原始证据。

[提示实验](../triage/coach_feedback.py)调用固定版本的 [Holmes 消息格式化方法](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/core/models.py#L19-L44)，在工具消息头追加一个 `tool_coach_hint` 字段。只读原请求和同次回复决定文案。字段名限已核对的词表，提示为简短英文，避免把实际筛选值、请求标识、Pod 名或日志片段写入新增文本。原始工具消息本身仍含私有数据。

1. 日志参数缺引号或缺值时，确认请求确有指定的 JSON 问题、回复中有唯一的工具标识和预期报错、工具收到的参数是空对象。只出现缺 namespace 的报错不足以生成提示。
2. 表格和 jq 查询必须带有完整的参数回显和可核实的正文。再核对归档的工具名、调用 ID、参数、状态、正文及图片。两处工具名冲突时不附提示。
3. 在副本上调用序列化方法。移除标记必须能逐字复原原有内容，工具给客户端的结果也须保持一致。读取带提示的消息时从恢复后的证据重新推导提示，逐字核对。工具正文中同名的普通 JSON 字段保持原状。

[本地重建](../scripts/coach_feedback_repro.py)的 24 份调查有 898 份回复。878 份原样保留，20 份能增加上述提示。每份分别测试移除提示、在消息头前添加空格、替换提示以及额外添加同名外层字段，80 个错误版本全部被拒绝。与原回复相比，消息正文总计增加 2,033 字节。假设原调查的轮次、请求和消息保留方式都不变，每条增加量乘以从首次可见到终稿的决策次数，合计 14,717 字节。该值没有考虑模型分词、缓存或采纳提示后的行为变化。

本实验只调用本地序列化方法，不加载真实工具、不发送模型请求。原始调查、复核和成绩保持不变。不同版本的序列化格式须另行验证。使用[同一批固定源文件](LOG_ARGUMENTS.md)和原始学习记录复现。

~~~powershell
python -B -m scripts.coach_feedback_repro --source C:\temp\holmes-source --out ./coach-feedback.json
python -m pytest -q tests/test_coach_feedback.py tests/test_coach_trial.py tests/test_coach_feedback_repro.py
~~~

## 给工具回复加提示会不会多调一次工具

在同一版本的 [Holmes 分派器](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/core/tool_calling_llm.py)上建立两个隔离实例。每组输入固定，只有第二个实例安装[提示适配器](../triage/coach_feedback.py)。九组输入包括四次日志参数缺引号、两次缺值、一次空对象、一次端点地址误读和一次表格列错误。每组重复一次原请求。四次缺引号的场景另外发送格式修正后的固定请求。

| 每组实验累计 | 原始分派 | 附加提示 |
| --- | ---: | ---: |
| 请求 | 22 | 22 |
| 重复被拒 | 9 | 9 |
| 到达模拟日志后端 | 4 | 4 |
| 到达模拟表格或 jq 后端 | 2 | 2 |
| 工具消息头新增提示 | 0 | 8 |

[对照脚本](../scripts/coach_dispatch.py)逐一比较原始请求、客户端 JSON 和去掉提示的模型消息。空参数对象、重复拒绝和后续成功回复都不加提示。只有合成请求交给分派器。另取 898 份历史回复，使用直接返回已保存结果的替身，确认输出与上一节独立生成的 20 条提示和 878 条原消息逐一相同。

- 工具只分派一次。原分派抛出的异常继续向上传递。构造或复验提示失败时保留原有结果，不补发请求。
- 仅当请求、客户端记录、可见消息都核对一致时，才在独立结果副本保存提示和校验值。序列化时原有工具输出或客户端记录已变化，或调用方另带有元数据时，不使用缓存的提示。
- 适配器仅在隔离进程中安装一次，不能叠加日志、端点或购物车提示实验。原调查从未收到这些消息。固定请求数的实验只验证适配器自身的行为，无法推断模型看到提示后是否选择额外查询。

~~~powershell
python -B -m scripts.coach_dispatch --source C:\temp\holmes-source --out ./coach-dispatch.json
python -m pytest -q tests/test_coach_adapter.py tests/test_coach_dispatch.py
~~~

## 成本和盲评各用哪份记录

[实验校验](../triage/coach_experiment.py)按请求标识连接发起、可见回复和工具归档。只接收独立登记的 V4 学习实验。原始答卷保留 `coach_feedback_mode=tool-errors-v1`，不允许自行填写提示数。归档核对通过后，索引和私有评分键记录 `coach_hint_count`。实验里即使一次也没触发，仍计入该组的分母。错误记录没有可验证的计数。盲审题面不显示实验标记。既有分数不变。

- 核算实际成本时，[成本脚本](../scripts/trajectory_cost.py)通过 `--feedback coach` 选择这一组。读取模型看到的原消息和记录的 token 数，不扣除提示。不能把事后插入提示的副本拿来估算实测用量。
- 回看证据时，每条回复只和此前出现的请求配对，重算并删除这一个已核验的元数据字段。提示遗漏、改写或与原请求不符时保留位置，屏蔽该条正文。整次调查能否参与实验统计要另外核对完整历史和工具归档。
- 两次历史查询的请求 JSON 有语法错误，工具收到空对象，回复只有资源类型错误。只有在无参数回显、归档为空参数、消息头和正文匹配、无已解析范围、无数据行且没有表头或已处理对象时，才可将它们保留为无提示的失败调用。不能据此判断目标资源为空。

[历史对照](../scripts/coach_history_repro.py)仅在内存中改变 24 份学习记录的工具消息。898 条回复合计可复核 20 条提示，13 份调查未触发。逐条移除、重复写入、替换提示的 60 个对照均未通过校验。轨迹、盲审视图、工具定位、纠错清单、查询和端点分析与原版相同。替换未来请求、回复和终稿后，475 个决策时点仍保留各自此前可见的内容。该实验没有观察到模型对提示的反应。

~~~powershell
python -B -m scripts.coach_history_repro --source C:\temp\holmes-source --out ./coach-history.json
python -m pytest -q tests/test_coach_experiment.py tests/test_coach_grading.py tests/test_coach_history_repro.py
~~~

## 在学习批次中启用纠错提示

**默认关闭。** 当前支持 V4 Boutique 的学习题，提示词版本为 `auto` 或 `v4`。开启后，Holmes 在工具回复中收到可核验的简短建议，自己决定下一步。适配器不会代发任何查询，也不会改写诊断或评分规则。

### 不调用模型的入口自检

准备[固定版本的本地源码](LOG_ARGUMENTS.md)后，可运行下列合成对照。无需历史答卷、集群或 API 密钥。输出文件名应尚未使用。

~~~powershell
python -B -m scripts.coach_dispatch --receipts-only --source C:\temp\holmes-source --out ./coach-receipts.json
python -m pytest -q tests/test_coach_launcher.py tests/test_coach_experiment_cli.py tests/test_coach_dispatch.py tests/test_laptop_samples.py
~~~

原始组与提示组各发出 22 次合成请求。9 份模拟调查中，8 份各有一条提示，1 份为零。核验后两组的工具数据和可用证据完全相同。另有 4 份对照在日志工具声称成功时缺少正文，均未通过整份记录校验。单独验证分派次数时，模拟后端只需确认请求到达，不足以作为完整的排障轨迹。

### 需要模型预算的实验

| 已有入口 | 在原命令中追加 |
| --- | --- |
| [单次](../scripts/holmes_pilot.py)或[批量](../scripts/holmes_batch.py) | `--coach-feedback` |
| [Windows 入口](../scripts/Run-Laptop.ps1)的 pilot 或 batch | `-CoachFeedback` |

- 真实运行会按原流程注入和重置故障，并产生 API 用量。批量实验请用新标签，先把启动次数上限设为 1。上限按尝试次数计算，无法限制单次 token 用量或金额。
- 使用固定版本的标准 Holmes CLI 和 Python 日志工具。可以与毫秒时间窗组合。不能同时启用日志参数、EndpointSlice 或购物车提示。即使允许测试题，纠错开关也不会接受测试池、留出集或其他题库。原始组和提示组各自使用独立的批次标签。
- [批次恢复](BATCH_RECOVERY.md)时复查待发布文件与提示数。缺失或不一致会停止发布。失败尝试保留用量和尝试记录，不能作为零提示成功样本。重启前先检查集群状态和已用额度。
- 通过[按模式拆分的盲评](GRADING_INPUTS.md#不同提示实验可以放在同一份盲包里吗)比较所有分配到该组的调查，另列工具错误、再次查询得到的目标证据和[成本](TRAJECTORY_COST.md#单独统计工具提示实验)。合成对照和历史重放都不能证明真实模型的诊断有所改善。
