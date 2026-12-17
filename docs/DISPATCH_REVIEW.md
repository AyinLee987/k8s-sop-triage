# 在发出工具请求之前复核一批操作

把已经可见的 Holmes 消息和最后一条待发助手消息交给 [dispatch_review.plan](../triage/dispatch_review.py)。使用原始消息字典，参数为 JSON 字符串。只需 Python 3.11+ 标准库。不需要 API 密钥、集群、工具回执归档或参考答案。当前只做本地检查，没有安装到在线调用流程，也不自动改写、拦截或重发请求。

## 直接查看本地记录

从仓库根目录选择一轮、整份调查或全部 24 份学习记录。单轮编号为助手轮次，不能填归档中的工具调用号。

~~~powershell
python -B -I -S scripts/dispatch_review.py --run FL04-r3 --turn 17
python -B -I -S scripts/dispatch_review.py --run FL07-r2
python -B -I -S scripts/dispatch_review.py --learn --json
~~~

第一条命令会指出本批第 2 项准备删除原来报错的两列，建议参考全程第 33 个请求。输出既不包含参数，也不包含修正稿的值。第二条命令会指出第 23 轮仍然对地址字符串取属性。最后一条输出机器可读的总数及逐项复核意见。

- 使用 `--stdin` 可从标准输入读一份 UTF-8 JSON 消息数组，最大 64 MiB。直接传数组，不传整个调查文件。实时检查时，数组需止于待发助手消息，配合 `--turn` 只查看目标轮。脚本会读取完整输入以验证 JSON，每个决定只取截至该轮的前缀。
- 选 `--run` 时只接受原始 FL 学习调查编号，选 `--learn` 时按固定名单读取，不遍历其他题库。压缩过或启用了实验提示的调查不在此入口的支持范围内。标准输入没有外层标记，调用方应提供未经压缩、未加实验提示的消息。
- 未指定轮次时，`counts` 包含所有决策点，`reviews` 只列有提醒的批次。指定后只输出这一轮，即使没有提醒。输入无法解析、目标轮不存在或所选批次身份有冲突时，程序退出码为 2，不输出部分报告。
- Windows 上中文输出采用 UTF-8。机器读取时加 `--json` 可使用纯 ASCII 的 JSON 表示。

## 在调用方检查最后一批

~~~python
from triage.dispatch_review import plan

review = plan(messages)
if review.state == "ready":
    for item in review.items:
        row = item.summary
        print(review.turn, row["position"], row["action"], row["advice"])
~~~

向本地报告写入 `review.summary()` 即可。不要序列化整个对象。只有 `preview` 的 `item.params` 含建议参数，可能有私有信息。应先在本地确认字段含义和对象范围。不能只替换执行器参数，否则助手记录、实际调用和回显会对应不上。

## 怎么找回对应的请求

- `turn` 是助手轮次。`position` 从 1 起算本批工具位置。`issued` 从 1 起算整段对话中工具请求的发出顺序。无关工具也占用编号。`prior` 按同样的发出顺序列出参考请求。所有编号都不依赖回包顺序。
- `ready` 表示批次可检查，`empty` 表示最后的助手消息没有工具请求。未完成的旧批次、缺失或重复的调用身份以及不一致的工具名会得到 `invalid`。没有提示无法证明请求有效。
- 每个位置最多一条建议。`verify` 表示需要人工确认。`preview` 也不保证修正能找到目标，仍需检查回包。

| 来源 | 触发时机 | 需要核对什么 |
| --- | --- | --- |
| [日志参数](LOG_ARGUMENTS.md)和[查询参数](QUERY_ARGUMENTS.md) | 能在报错位置定位一个缺引号的值，或明确缺少一个日志筛选值 | 只有原值完整时才考虑补引号，缺值需人工确认 |
| [日志筛选](LOG_RETRIES.md) | 所有受支持的包含分支都会被排除，或补引号后仍会冲突 | 确认哪些行要保留 |
| [空页重试](LOG_RETRIES.md) | 在上次可独立核验的空页上推算，换成这组条件最多仍能留下零行 | 检查时间窗、筛选条件和日志是否更新 |
| [表格删列](TABLE_COLUMNS.md) | 同范围报错后正要删去问题列 | 查看保留所需列的改法。有整行筛选或容器下标风险时只提示核对 |
| [容器下标复查](TABLE_COLUMNS.md#已经越界又准备读取第二个镜像) | 上一次同范围报错明确指出只有一项，本次仍取第二个容器的镜像 | 按对象核对容器数量、名称和镜像，保留原请求 |
| [EndpointSlice](ENDPOINT_DISPATCH.md) | 最近同范围、同筛选的回包支持复核 | 检查地址、就绪、端口和长度单位。仅在满足严格复发条件时预览地址改法 |

两类日志提醒重合时优先展示无需假设旧快照不变的筛选冲突，保留先前空页编号。同一批的请求不能把彼此尚未返回的内容当作证据。同批里已经有相同的修正查询时，对应候选会被抑制。

### 区分待发批次和暂停中的批次

[固定版上游](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/core/tool_calling_llm.py#L1676-L1712)在记录请求之后才标记需要前端处理或审批的工具。它们已进入处理流程。不能把一条仍在等待的旧助手消息当成新请求改写，或在副本中沿用旧审批状态。

检查器遇到 `pending_frontend`、`pending_approval`、`approval_token`、`pending_approvals` 或 `pending_frontend_tool_calls` 字段就返回 `invalid`。检查范围包括前缀内消息、每个工具请求和函数对象。即使值为空或为假，也无法证明这是一条全新消息。不会通过搜索正文或参数字符串判断，也不会删除、打印或更新这些字段。请将暂停中的调查交由原有恢复流程处理。

## 补引号也要重新检查

只识别原有诊断器支持的日志时间、日志筛选值、表格文本筛选和标签选择器。参数提醒中的 `field` 是字段名称。遇到缺值，检查器不会把用于解析验证的空值作为候选。一次改动只补一个值的引号，不试着补全任意 JSON 或评价查询表达式本身。

先核对已经发出的请求和本批全部候选，参数等价性只覆盖同一工具、相同解码参数和已知的可省略空字段。发现重复时不给出修正稿。即使本批有两种不同写法能修成相同请求，也会同时保留人工核对。随后用补引号后的临时副本再跑一次日志、表格和端点检查。如果修正后的请求仍触发提醒，只说明复核原因，不会串联另一项修改。其余提醒沿用原消息计算。没有新提醒不能证明请求一定可执行。

是否还有风险和是否能再给一份草稿要分别检查。例如同批另一项已经读取正确的地址时，补引号后仍在地址字符串上取属性的请求只提示核对。对删列请求，取此前最近一批同范围表格。成功查询早于报错时，保留对最近报错的引用。成功查询晚于报错时，不用旧报错判定删列。最近同批有多个候选且其中有匹配报错时，不单独指定其中一个作为依据。

## 学习记录上的核对

逐轮截断 24 份 FL 原记录，共有 451 轮发出 898 个请求，另有 24 轮最终答复。共在 11 份调查的 22 个请求上给出提醒，8 个可预览，14 个需核对。先看不依赖补引号的 15 个请求，来自 7 份调查。8 个日志提醒由 4 个互斥条件和 5 个零上界重试合并，其中重叠 1 个。其余为 1 个表格请求和 6 个 EndpointSlice 请求。这部分的 2 个可预览建议分别来自 FL04-r3 的第 36 个请求和 FL07-r2 的第 57 个请求，对应归档 #35、#56。

另有 7 个参数问题，4 个日志值和 2 个查询值可以补引号，1 个日志筛选值缺失。7 个都在下一轮看到可核对的工具错误。5 次日志调用的外层状态为错误，2 次查询在外层显示成功，正文却显示资源参数未正确送达。查看 FL09-r1 第 13 轮可见表格筛选值的例子。

先在前缀上确定建议，再按调用 ID 映射到存档，与独立的各项检查核对。前一组 15 个请求中有 10 个的归档位置与发出顺序不同。替换所有非工具消息正文不改变这些输出。比较范围只包括原轨迹上的机会，无法推断采纳后的模型行为、根因命中率或净费用。

~~~bash
python -m pytest -q tests/test_dispatch_review.py tests/test_dispatch_review_mixed.py tests/test_dispatch_review_cli.py tests/test_dispatch_review_runs.py
python -m pytest -q tests/test_dispatch_arguments.py tests/test_dispatch_recheck.py tests/test_dispatch_secondary.py
~~~

## 生成一份待发消息副本

[本地草稿函数](../triage/dispatch_draft.py)从同一个决策前缀重新计算建议。它不接收外部替换文本，不修改原消息，也不会调用工具。请先把待发请求和其他历史消息分开保留。只有 `summary()` 可以用于报告。

~~~python
from triage.dispatch_draft import prepare

draft = prepare(messages)
print(draft.summary())
~~~

| 状态 | 处理 |
| --- | --- |
| `ready` | `draft.positions` 列出本批修改的位置，从 1 起算。仅在本机检查 `draft.message`，其中可能含私有参数和原始对话 |
| `unchanged` | 所选范围内没有修订候选。其他建议和人工核对项仍可能存在 |
| `held` | 修后发生重复、出现新的提醒或影响同批其他提示，不输出部分修订 |
| `invalid` | 无法确定待发批次或调用身份 |

补引号只增加一对引号。表格或端点修正只重写 `columns` 或 `jq_expr` 对应的 JSON 值，不重排键，也不重写其他字段。修改后整批重新检查。所有其他提醒必须逐项保留，人工核对项不会自动消失。原样恢复改过的参数字符串后，整条消息必须能和输入对上。

内存里的消息有时会在元数据中保留原工具列表的引用。副本将各顶层字段单独复制，改写不会连带改变元数据。返回前逐一核对改过的参数字符串，并把它们临时换回原文来比较整条消息。原先未改的位置、参数以外字段和 JSON 值的类型必须完全一致。若助手消息同时给出另一种工具调用形式、顶层参数或回复身份，无法确定以哪一处为准，停止生成副本。

对 475 个原决策前缀逐一运行，8 个生成副本，467 个保持原样。8 次中有 7 次带另一项并行请求。7 项的原参数和调用编号都未改动。6 处缺引号各增加两个字符，另两处只改一项列定义和一条地址表达式。重查这 8 份副本都没有新修改。这里仅核对消息构造，原回包不能用来评价修订后的查询。

~~~powershell
python -m pytest -q tests/test_dispatch_draft.py tests/test_dispatch_draft_mixed.py
~~~

## 发出前和回包后分别能发现什么

~~~powershell
python -B -I -S scripts/dispatch_review.py --learn --compare-replies
python -B -I -S scripts/dispatch_review.py --learn --compare-replies --json
~~~

[对照脚本](../scripts/dispatch_comparison.py)先冻结每个待发前缀的提醒，再按工具调用 ID 对上原回包和归档。回包后只计[本地复核队列](TRAJECTORY_REVIEW.md)中已核对的工具提示，不包含最终报告的格式建议，也不把队列里附带的发出前提醒算第二遍。即使同一请求前后两次触发，也只计一份回包。4 份调查只能核对工具记录，保留这一限制。工具提示并不验证最终报告。

| 触发时点 | 独立请求 | 外层成功 | 发出前有草稿 | 首次进入上下文的 token | 含后续重复携带的 token |
| --- | ---: | ---: | ---: | ---: | ---: |
| 仅发出前 | 12 | 4 | 1 | 6,943 | 42,744 |
| 两个时点 | 10 | 5 | 7 | 1,491 | 11,109 |
| 仅回包后 | 12 | 12 | 0 | 3,270 | 22,745 |
| 合计 | 34 | 21 | 8 | 11,704 | 76,598 |

两边各有 22 条提醒。只看回包后的 12 条里，正文有 6 次地址索引、3 次列定义、2 次选择器及 1 次 jq 语法问题，外层均显示成功。只看发出前的 12 条里，有 7 次日志空页、1 次工具拒绝重复请求、3 次端点字段复核和 1 次表格删列。这些现象的含义不同。空页可能是有效的排除证据，删列可能符合调查目的，提醒不能作为判错依据。

发出前的 8 份草稿中有 7 份在下一轮看到匹配调用的工具问题，另 1 份的后续表格返回了 12 行却缺少目标列。两个时点指向同一次调用不保证指向同一个问题，也没有测过改写后的真实回包。上述[上下文计数](TRAJECTORY_COST.md)只反映这些历史回包的大小和携带次数。

所有记录都完成核对后，才打开盲评成绩，使用[原始快照校验](TRAJECTORY_REVIEW.md)核对 27 份输入。只接受完整的 `--learn` 名单。个人消息、单份记录和指定轮次都不会进入这项对照。

| 按调查去重 | 调查数 | 原判通过 | 原判未通过 |
| --- | ---: | ---: | ---: |
| 发出前有提示 | 11 | 6 | 5 |
| 回包后有提示 | 11 | 5 | 6 |
| 至少有一份发出前草稿 | 7 | 3 | 4 |
| 至少一个时点有提示 | 12 | 6 | 6 |
| 两处均无提示 | 12 | 10 | 2 |

10 份调查在两个时点都有提示，但只有 7 份至少有一次指向同一个请求。这组学习记录曾用于开发规则，不能估计新题命中率。工具检查无法覆盖另外 2 份未通过的调查，它们出现在[报告格式复核](TRAJECTORY_REVIEW.md)中。

~~~powershell
python -m pytest -q tests/test_dispatch_comparison.py tests/test_dispatch_comparison_report.py tests/test_review_queue_audit.py
~~~

## 只改已经可以解析的字段提取方式

如果要把补引号留给人决定，可按下面的方式生成副本。

~~~python
from triage.dispatch_draft import prepare
from triage.dispatch_review import plan

draft = prepare(messages, projections_only=True)
if draft.state == "ready":
    remaining = plan([*messages[:-1], draft.message])
    print(draft.summary(), remaining.summary())
~~~

此时只接受原审核中已有的表格列和端点地址预览。不会先补引号再尝试发现新的字段改法。日志和两种查询中缺失的引号都原样保留，连同原来的建议一并核对。若修改会改变剩余建议的内容、次序或候选参数，整批返回 `held`。重复使用同一选项不会继续修改。开关必须为布尔值，省略时维持原行为。

475 个学习前缀中有 2 个生成副本，分别修改表格和端点字段，两批各有 1 个同批请求原样保留。另有 6 个补引号候选未采纳。这个限制只约束修改种类。原始参数能解析也可能在工具审批、重复检查或执行中被拒，不能据此限制后端读取量或费用。

## 同批混合三种修改时的分派实验

在 Linux 上按[查询对照的本地复现说明](QUERY_ARGUMENTS.md#本地复现)准备 Python 3.11 以上、Pydantic 2、固定版 Holmes 源文件和 jq 1.8.1。使用仓库自带的[表格打印样例](TABLE_COLUMNS.md)，输出路径须未被占用。

~~~bash
python3 -B scripts/dispatch_draft_controls.py --source /tmp/holmes-source --jq ./jq-linux-amd64 --printer experiments/tableprinter/printer.json --out ./mixed-control.json
~~~

[实验脚本](../scripts/dispatch_draft_controls.py)只接受固定样例。四对输入来自 Service 和 EndpointSlice，各有字段齐全和缺失两种对象。第一批触发表格列格式和地址取值错误。第二批含一个无须改动的 Pod 检索，以及重复的地址错误、日志筛选值缺引号和删列表格。两边都先生成待发副本，与手写预期逐项核对。一边照旧发出，另一边采纳第 2、3、4 项的修改。

| 四组累计，两批合计 | 原请求 | 采纳副本 |
| --- | ---: | ---: |
| 工具请求 | 24 | 24 |
| 外层成功 | 20 | 24 |
| 进入查询实现 | 20 | 20 |
| 查询正文报告错误 | 12 | 8 |
| 进入模拟日志后端 | 0 | 4 |
| 第二批每组取到的地址 | 0 | 4 |
| 第二批目标表格总行数 | 8 | 8 |
| 表格目标字段完整的组数 | 0 | 2 |

两边保留第一批的 8 个查询错误。地址样例在四组中重复使用，不能算成 16 个独立地址。另两组原始对象缺字段，改写无法补齐。修正日志参数让请求到达了原本没有执行的后端。工具请求次数相同不能推出读取次数、返回长度或费用相同。

两边分别加载固定版的分派、重复检查、参数转换和序列化逻辑。同批请求使用相同的前序历史，在内存中依次执行，按逆序返回消息。核对首批请求和回包、第二批原稿、未改动的同批工具记录与回复。另核对只换执行参数会造成助手记录与回包不匹配。地址查询在合成对象上运行真实 jq，表格使用固定的打印器输出，日志返回合成行。没有启动完整 CLI、并发调度、模型或集群。结果只反映这些固定输入。

### 保留日志参数原样时

给上面的命令增加 `--compare-projections` 并更换输出路径。报告第 2 版另含 `projections_only`。该组在第二批只采纳第 2、4 项。逐条核对日志请求、客户端记录和回复与原始组相同，两个修改的查询及其记录和回复与全部采纳组相同。

四组共发出 24 个请求。只改字段提取时，查询执行 20 次，正文报错 8 次，日志后端未执行。每组仍取到 4 个地址，仍有 2 组表格目标字段齐全。地址中包括未就绪端点，不能当作可用实例数。保留日志原文也保留了 4 个参数错误，外层成功仍为 20 次，这一组拿不到日志证据。

## 首次查询也能提示的写法

~~~powershell
python -B -I -S scripts/dispatch_review.py --run FL04-r3 --turn 16 --static-checks
python -B -I -S scripts/dispatch_review.py --learn --static-checks --json
~~~

在 [plan](../triage/dispatch_review.py) 和 [prepare](../triage/dispatch_draft.py) 中使用相同的 `static_checks=True`，也可以同时指定 `projections_only=True` 来限制草稿。省略开关则保持原来的提示和 JSON 第 1 版。选用时报告第 2 版带有 `static_checks` 标记，新增的 `query_static` 项只有人工核对建议，无先前调用编号和候选参数。

[检查器](../triage/query_preflight.py)只看当前一条请求。要求参数结构完整，范围为 `boutique`，工具和写法都在已支持的集合内。

- [jq 对象中的默认值](JQ_COMPATIBILITY.md)只检查一个字段路径直接用 `//` 回退到字符串的情形。部分版本无法编译。加括号后仍会把 `false` 当作应取默认值的情形。
- EndpointSlice 地址元素是字符串。若继续读取其 ip 属性，空列表可能让这一操作根本没有发生。未看回包时也无法确认实际解析出的 API 版本。
- Service 端口和选择器列、EndpointSlice 服务标签列只认[已复现实验](TABLE_COLUMNS.md)中的完整错误写法。不会猜测某个容器下标一定越界。若已看到同范围的越界诊断，默认检查还会核对[重试时是否又取第二个镜像](TABLE_COLUMNS.md#已经越界又准备读取第二个镜像)。
- 字段选择器整个值是字符串 `null` 时，先核对筛选意图。不自动清空，不把 JSON 空值、标签条件、文本筛选或包含该词的字段表达式一并判错。

同一位置只显示一条提醒。有明确依据的地址改稿仍可预览。有字段选择器风险时优先核对它，暂不提供仅修改取值字段的候选。补引号后的临时副本和所有改稿也使用相同检查。没有历史的两条同批请求不能相互作为依据。

在 24 份原始 FL 记录的 475 个前缀、898 个请求中，开启后共 34 条提醒，覆盖 12 份调查。原来 22 条提醒和 8 个草稿均未变化。新增 7 条地址、2 条列定义、2 条字段条件和 1 条 jq 默认值提醒。实际执行是否触发对应错误要另看回包。这里没有改变线上分派行为。

~~~powershell
python -m pytest -q tests/test_dispatch_static.py tests/test_dispatch_draft_policy.py tests/test_dispatch_draft_controls.py
~~~

## 核实首次查询的具体错误

~~~powershell
python -B -I -S scripts/dispatch_review.py --learn --static-checks --compare-replies
python -B -I -S scripts/dispatch_review.py --learn --static-checks --compare-replies --json
~~~

[对照报告](../scripts/dispatch_comparison.py)先冻结发出前的提示，再用调用 ID 对齐发出记录、可见回复和客户端存档。第 2 版在 `query_static` 对应行上增加 `static_reason` 和 `static_outcome`，汇总见 `static`。其他提示仍按同一次请求对照，不把所有交集都算作已核实的同一处错误。

| 24 份原学习记录 | 默认检查 | 加上查询写法 |
| --- | ---: | ---: |
| 发出前有提示 | 22 | 34 |
| 回包后有提示 | 22 | 22 |
| 两个时点指向同一个请求 | 10 | 21 |
| 只有回包后提示 | 12 | 1 |
| 两个时点合并去重 | 34 | 35 |
| 发出前有提示的调查 | 11 | 12 |
| 其中原判未通过的调查 | 5 | 6 |

[具体回包核对](../triage/query_outcome.py)对新增的 12 个请求逐一检查。6 次地址索引报错明确指向字符串上的 ip 属性。Service 和 EndpointSlice 各 1 次报错符合列定义和相应的列下标诊断。2 次字段选择器错误核对了完整的报错格式、资源类型、标签条件和字段值。另 1 次对齐了完整 jq 表达式回显和指向 `//` 的单条编译诊断。这 11 次记为 `exact`。另 1 次地址查询返回空列表，记为 `untested_address`。它也留在分母里。

仅工具错误大类吻合记为 `category_only`，例如另一列越界或没有指出具体值的选择器错误。无报错、其他类型错误、无法验证诊断分别记为 `no_diagnostic`、`different_error`、`unverified`。例如无法对上发现 API 版本的地址请求不能确认。身份或归档内容冲突则整份比较停止。

加入 jq 兼容性检查前，发出前有 33 条提示，与回包后的提示重合 20 条。新增提示把同一请求上的覆盖从 20/22 提高到 21/22，合并去重仍是 35 条。剩余一条只在回包后捕获的提示是容器下标越界。首次请求看不到各对象的容器数量。两个时点的检查都开发于这批原记录。这些数字衡量提醒时机，无法估计新题召回率、额外可解的故障数或净成本。成绩只在所有请求核对完成后读取，沿用原判。

~~~powershell
python -m pytest -q tests/test_dispatch_outcomes.py tests/test_dispatch_comparison.py tests/test_dispatch_comparison_report.py tests/test_jq_fallback.py
~~~

## 同批请求是否总能看到相同的历史

[前面的混批对照](#同批混合三种修改时的分派实验)固定了每个工具所见的前序历史，便于只比较改稿。[固定版 Holmes 的线程池](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/core/tool_calling_llm.py#L1485-L1674)给各个工作线程传递同一个列表。主线程收取某条结果后，会把记录加入列表，另一个线程开始检查时可能看得见。不要根据助手消息中的位置推算谁先检查。

[顺序实验](../scripts/dispatch_order_controls.py)校验固定的七份源文件后，抽取写入助手历史、线程池提交、收取回包和工具分派的代码。每批只有两条手写的表格请求或两条手写的 jq 请求。使用线程屏障等到两条都进入查询再允许返回，或用事件让一方等到另一方已写入历史才开始检查。两种工具的结果相同。

| 每批进入模拟查询实现的次数 | 一起进入 | 左边结果先入历史 | 右边结果先入历史 |
| --- | ---: | ---: | ---: |
| 相同请求，都省略可选空值 | 2 | 1 | 1 |
| 相同请求，都显式提供空值 | 2 | 2 | 2 |
| 左边显式提供空值，右边省略 | 2 | 1 | 2 |
| 不同取值字段，都可解析 | 2 | 2 | 2 |
| 不同取值字段，都缺引号 | 2 | 1 | 1 |
| 上一组分别采纳两个补引号预览 | 2 | 2 | 2 |

[分派前的重复检查](QUERY_ARGUMENTS.md)使用解码后的原始参数。工具转换后保存的参数省略了可选空值。原先不同的畸形输入又都会解码失败并退回空对象。这解释了为什么完全相同的请求可能被执行两遍，而意图不同的请求也可能被拒。

36 批 72 个请求，10 个被拒，62 个进入模拟查询，其中 8 个收到空对象。只测调用与参数，不代表查询可用或有多少个 API 请求。日志、表格和 jq 的 810 个 FL 原请求中，同一批同一工具组成 382 对。比较两边解码参数、存档参数及已知可省略空值，没有见到这组实验的重复情形。实验不能证明历史调查浪费了这部分费用，也无法估计各个顺序在线上出现的概率。

按[本地复现说明](QUERY_ARGUMENTS.md#本地复现)准备固定版 Holmes 源码、Python 3.11 以上及 Pydantic 2。此实验无需 jq 或集群。模拟响应、工具后端和事件输出，不启动 CLI、模型或人工审批流程。

~~~bash
python3 -B scripts/dispatch_order_controls.py --source /tmp/holmes-source --out ./dispatch-order.json
python3 -m pytest -q tests/test_dispatch_order_controls.py
~~~

## 传入尚未写入历史的响应对象

[实验用的响应副本](../triage/dispatch_response.py)只接受受信任的本地模型对象和之前的纯消息历史。尚未挂入 HolmesGPT。使用时机在完整响应合并后、写入第一条本轮助手消息之前。参数 `history` 不得包括本轮，`response_message` 是本轮助手对象，不能用归档中的字典或整段流事件代替。

~~~python
from triage import dispatch_response

candidate = dispatch_response.prepare(history, response_message, projections_only=True)
print(candidate.summary())
~~~

调用方必须显式选择是否只改字段提取方式。对象检查始终开启查询写法提醒。只在 `ready` 时返回 `candidate.message`。该对象含私有信息，只供本地核对。它没有通过真实工具的授权、执行或结果校验。

- 核对和上游相同的精简序列化结果、未精简的结果和工作线程直接读取的对象属性。任何一处工具身份、顺序或参数字符串不同，均不提供可用副本。
- 检查审批和前端暂停标记，包括在序列化时隐藏的字段。额外属性与已声明字段同名、同一函数实例被不同调用共用、缺失助手角色等情况也会停止。
- 只生成深拷贝，在副本中单独替换获选的参数。重读原对象和副本，核对完整字段和精简历史，避免只改到其中一处。

用 Python 3.11 以上、Pydantic 2，从仓库根目录运行以下实验。2 个正常样例和 7 个反例都使用手写对象，其中两个对象在序列化后完全相同，却只有一个共享函数实例。未加载真实模型客户端，没有核实特定模型供应商的额外元数据、签名、重试和回调行为。不要将任意外部反序列化对象交给此函数。

~~~bash
python3 -B -m experiments.dispatch.response_models
python3 -m pytest -q tests/test_dispatch_response.py tests/test_dispatch_copy.py tests/test_dispatch_paused.py
~~~

## 从响应对象到线程池的对照

按[前面的混合分派实验](#同批混合三种修改时的分派实验)准备固定源文件、Pydantic 2、jq 和表格样例。运行以下命令，输出路径不能已存在。

~~~bash
python3 -B scripts/dispatch_pool_controls.py --source /tmp/holmes-source --jq ./jq-linux-amd64 --printer experiments/tableprinter/printer.json --out ./pool.json
~~~

[实验](../scripts/dispatch_pool_controls.py)在 [Holmes 写入助手消息之前](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/core/tool_calling_llm.py#L1483-L1495)决定使用原对象还是待发副本。两批都经过固定版本的历史记录和线程池代码。每个线程在调用工具前，对照刚刚写入的请求、对象实例、工具名、编号和原始参数字符串。再核对实际响应、回包内容和客户端记录。先核对收取次序，最后才按调用 ID 将两组结果配对。

四组输入、三种选择，分别控制为正序和逆序执行。每个工作线程在前一个结果已加入历史后开始检查。24 次合成调查共 144 个工具请求，所有工作线程读到的参数都与历史一致。对齐后 72 对记录和回包完全一致。每种顺序下的三个组分别复现了[原来的字段收益和读取代价](#保留日志参数原样时)。每种选择在一个顺序下是 24 个请求，不能把反向重复当成新样本。

使用合成的 Pydantic 响应、模拟时钟、实际 jq 和固定表格输入，没有执行历史命令、连接集群或调用模型。强制两种执行次序用于核对一致性，没有覆盖任意线程交错。实验只抽取上游的已核验代码片段，未验证完整客户端、审批暂停、压缩或流式回调。

## 最近一批里有多个同 Pod 空页

同一命名空间、同一 Pod 的上一批查询同时发出时，分别检查每份回包。只有全部可核验且每份在新条件下都找不到旧行时，才给出一次 `parallel_zero` 提醒。保留所有前序编号，不汇总旧行数，也不自动拦截请求。[并行重查实验](LOG_RETRIES.md#同时返回了几张空页下一步怎么判断)区分发出时提醒和事后回包核验。
