# 表格有结果时，还能看到原先要查的列吗

FL04-r3 的第 33 次调用在第 16 轮发出，第 17 轮看到列下标报错。第 35 次调用到第 18 轮能看到 12 行，资源、筛选条件和保留的三列均相同，却刚好少了第 4、5 列。那 12 行无法用来核对原先要查的端口号和 app 选择器。仍应查看这两列的修正建议。

## 三处可以具体定位的列问题

| 记录与调用 | 确认到的现象 | 建议 |
| --- | --- | --- |
| FL04-r3 #33 | 服务端口路径被当成数组下标。选择器列也有同类问题，在合成输入上单独解析会报错 | 端口列表逐项读端口号，直接读取 app 选择器。保留两列的位置和别名 |
| FL10-r3 #42 | EndpointSlice 的第 2 列将包含点号的标签键当成带引号的下标 | 这次有文本筛选。转义键名中的点后，先按名称核实匹配对象，再检查端点和就绪状态 |
| FL02-r3 #5 | 第 6 列读取第二个容器时，至少一处只有一个元素 | 先检查容器名称和每个容器各自的镜像。保留人工复核，不替换成第一项或整个列表 |

第一行的原报错只指向端口。另一个错误由独立解析发现，不能断定该次工具执行已走到第二列错误。标签修正不表示已经验证关联服务，服务自身的端口号也不能用作容器实际监听的证据。

## 在删列请求发出前提示

`triage.table_dispatch.plan(messages)` 接受截至当前助手发出批次为止的消息。无需原始工具归档、当前批次回包和最终报告。返回的 `summary` 只含位置、已知类别和建议类型。`params` 是仅供本地检查的修订稿，可能含私有值，不能直接对外展示。没有执行或自动改写任何请求。

- 只对同种资源、命名空间与完全相同的筛选条件做判断。最近一批同范围表格必须只有一次可核对的列报错。本次请求必须恰好等于删掉这些列并保留其他参数后的请求。
- 如果最新结果已经覆盖此前的错误、同一范围有多个并行候选、存在尚未完成的批次，或历史里已经请求过同一删列版或修正版，则不给出重复修订稿。
- 修订稿保留列顺序、别名和其余字段。文本条件会对渲染后的整行匹配，恢复列可能改变返回的行。存在非空文本筛选时只提示人工核对。指定容器的下标越界也只提示核实。

在 24 份学习记录中，57 批共 67 次表格查询，只有一次满足条件。在 FL04-r3 第 17 轮收到上一轮发出的第 33 个请求的错误后，第 36 个发出的请求准备删除原第 4、5 列。它在归档中位于 #35。先看当时的请求和错误即可给出保留端口、选择器的候选，然后才核对第 18 轮看到的 12 行。无法推断模型是否会采纳修改。

使用 [本地复核清单](TRAJECTORY_REVIEW.md) 的 `--review-queue` 可在对应记录中查看提醒。它不改变优先级，也不展示参数值。运行 `python -m pytest -q tests/test_table_dispatch.py tests/test_table_dispatch_queue.py` 核对合成前缀和本地清单。

## 已经越界，又准备读取第二个镜像

如果上一次同范围 Deployment 表格的完整回包明确指出下标 1 超出了长度 1，而本次仍取 `.spec.template.spec.containers[1].image`，分派前会提醒检查数量、容器名和镜像。即使只换了别名或列顺序，提示仍定位到本次请求中的列。上次报错没有指明对象，快照也可能变化。首次请求无法凭下标判断是否会出错。

- 两次必须使用相同种类、命名空间、字段条件、标签条件和文本筛选。缺少可信回显、最新一批有多个同范围候选、出现了更新的同范围结果或本批有冲突时，不会选用旧报错来确认这次风险。
- 本地清单的 `column_checks` 此时有 `retry: true`，派发复核显示 `table_retry`。仅提示核对，不会把原列标为已删除，也不将下标改为 0 或通配符。补引号才暴露同一问题时，会一并提示，暂不提供只修引号的草稿。
- 回放区分后来再次报错、返回空表和返回数据。即使表格有行，也要按对象核对目标值。表格有行数不能证明第二个镜像存在，更无法据此识别上一次越界的对象。

24 份原始调查中没有这类重试。新增行为在合成前缀上验证，未增加历史提醒数。可运行 `python -m pytest -q tests/test_table_container_retry.py` 核对。

## 如何复核

按[本地补查清单](TOOL_LOCALIZATION.md#在私有复核包中跟进工具错误)生成带 `--tool-checks` 的新批次，查看本地 `tool_checks.md`。机器可读的 `column_review.columns` 从 1 开始编号，和数组下标分开。只有完整、可见、有唯一对应关系的工具调用及回包才有资格参与。[建议生成器](../triage/table_columns.py)核对资源种类、完整错误、列顺序和其余简单路径。别名、筛选条件、命名空间和无关列全部保留。未覆盖的表达式仍走通用复核。

对错误可见之后发出的同类请求，只有参数完全等于以下两种变换之一、表头一致且返回非空时，才记录到 `column_review.later`。

- `dropped` 只去掉了问题列。无文本筛选时保留预览或人工检查。
- `repaired` 列定义与修正稿一致。外层动作转为核实目标，检查单元格有无值、对象是否对应。这里没有按空格切分行来猜测单元格。

切换工具、另改筛选等情况不会建立这种对应关系。缺少对应关系时不能判断整次调查还没查到目标。表格对照不合入日志、端点字段的 10 条补查引用。原清单的 20 个工具错误中有 13 个预览、5 个人工核查和 2 个需核实目标。加入整行筛选检查后，变为 12 个预览、5 个人工核查和 3 个需核实目标。只变动了 FL10-r3 的 #42。没有运行历史查询或给修正稿打分。

在 `--tool-checks` 和 `--review-queue` 中，非空文本筛选会让可修正的列错误从预览改为核实目标，即使之后没有补查。工具清单保留原先的 `column_review` 用于比对历史参数。使用清单时应读外层 `action`，此时为 `verify`，`text_filter` 为真，`edits` 为空，不进入最早可预览项。两个清单均不显示筛选内容。原提示实验的回执未变。字段选择器和标签选择器针对对象本身，单有这两种条件不会触发整行筛选提醒。

## 为什么通配符也可能误导

[client-go v0.36.1 的本地测试](../experiments/kubequery/columns_test.go)使用内存对象，允许缺键。两个容器分别给出 A、B 两个镜像。三个容器中间一项缺少镜像时，通配符仍返回 A、B。第二个显示值在后一组来自第三个容器。这个缺键对象是刻意构造的解析器对照。不能推断真实工作负载也有同样的缺失。

同一测试还分别重现三次解析错误和一次求值越界。保留转义点能读到带点标签键。去掉转义在正常样本上丢失标签，在人为添加嵌套键的样本上读到干扰值。JSONPath 语法见 [Kubernetes 文档](https://kubernetes.io/docs/reference/kubectl/jsonpath/)。验证范围仅限该版本的 JSONPath 解析器，未验证原集群版本、表格渲染或传输过程。

~~~powershell
python -m pytest -q tests/test_table_columns.py tests/test_tool_checklist_columns.py tests/test_table_filter_queue.py tests/test_table_literals.py
go -C experiments/kubequery test -mod=readonly -count=1 -v ./...
~~~

## 如何保留第二个容器的位置

[固定投影实验](../scripts/container_projection_controls.py)把同一批 8 个合成 Deployment 分别按单页、两页和倒序两页提供，另测空列表。经过固定版 Holmes 的分派和 jq 查询脚本，Kubernetes 读请求由本地函数应答。核对每次请求的路径、分页标记、响应总数、每个对象的名称、命名空间、UID、resourceVersion、行序和字段类型。只取模板里的普通容器，不把初始化容器计入。资源版本只用于原样核对。

| 每个非空布局的 8 个对象 | 现象 |
|---|---|
| 只列出镜像，跳过缺键和 `null` | 5 个对象列出至少两个镜像，其中 2 个的第二个显示值来自第三个容器 |
| 直接取下标 1 的镜像 | 4 个有值，另 4 个均得到 `null` |
| 按原顺序保留容器名和镜像 | 4 个第二项有镜像，2 个第二项镜像缺失，1 个只有一个容器，1 个未提供容器数组 |

最后一种查询使用下面的固定表达式。缺键和显式空值都可能投影为 `null`，不能据此细分两者。部分样例特意删除字段以测试读取不完整对象时的表现，未验证能否提交为工作负载。镜像可见不能证明运行时容器已经启动。

~~~jq
.items[] | {deployment:.metadata.name,namespace:.metadata.namespace,uid:.metadata.uid,resourceVersion:.metadata.resourceVersion,containers:(.spec.template.spec.containers | if type == "array" then map({name,image}) else null end)}
~~~

三版各 12 次请求、18 页、72 行。总计 36 次请求、54 页和 216 行，重复核对同一批合成对象。没有运行历史表达式、模型或集群。不能据此估计真实缺失率或还原旧的出错对象。

按[参数实验](QUERY_ARGUMENTS.md#本地复现)准备固定源码、Python 和 Pydantic，再按[jq 对照](JQ_COMPATIBILITY.md#本地复现)准备三份固定的 Linux AMD64 可执行文件。

~~~bash
python3 -B scripts/container_projection_controls.py --source /tmp/holmes-source \
  --jq16 ./1.6/jq-linux64 --jq171 ./1.7.1/jq-linux-amd64 \
  --jq181 ./1.8.1/jq-linux-amd64 --out ./container-projections.json
python3 -B -m pytest -q tests/test_table_container_projections.py tests/test_service_targets_controls.py
~~~

## 删列和修列各花一次查询会怎样

对固定的服务和 EndpointSlice 各造一对对象列表。第一份列表完整，第二份只删掉第一个对象的目标键。两份都有同一个完好的第二对象，避免把旁边那一行看成目标。每种输入先重现列定义报错，再分别只删列或修正列，两个分支各有一次补查机会。

| 目标 | 保持原错误 | 只删列 | 保留列并修正 |
| --- | --- | --- | --- |
| frontend 服务，字段齐全 | 无数据行 | 两行名称 | 80、443 两个端口和选择器 store |
| frontend 服务，缺 app | 无数据行 | 两行名称 | 同样两个端口，选择器显示 `<none>` |
| edge-a 切片，字段齐全 | 无数据行 | 两行名称 | 服务标签 frontend |
| edge-a 切片，缺服务标签 | 无数据行 | 两行名称 | 服务标签显示 `<none>` |

只删列时，同一资源的两种输入产生完全相同的回包，4 组都无法核实所需值。修列后 4 组也都返回两行，其中 2 组能读到完整目标值。按行数或有无报错评价补查，会把两种处理判成一样好。复核清单会把参数匹配的补查标成需核实目标，两种缺键情况都保留这个提醒。

[固定输入程序](../experiments/tableprinter/main.go)在内存中调用 [kubectl v0.36.1 表格打印器](https://github.com/kubernetes/kubectl/blob/v0.36.1/pkg/cmd/get/customcolumn.go)。4 次报错都有表头写入标准输出。程序保留这些字节并用固定前缀模拟命令行错误。接着，[实验脚本](../scripts/table_column_controls.py)核对文件摘要，把两路输出交给[固定的 Holmes 表格脚本](TABLE_SELECTORS.md#过滤前有几行)。它在命令失败时把表头置空，保留错误并返回零行。成功组逐字核对了表头及两行数据。

建议生成器只能看到原始错误轮。生成的查询参数必须与单独编写的 Go 修正模板完全相同。随后分别接上删列组、修列组，检查清单的建议和证据可见时间。只有这个封闭实验的单元格都不含空格、顺序固定，才可以按空白拆分核对。不要将这种拆分用于任意历史表格。

在 Linux 下使用[前一实验的固定版源码和 jq](TABLE_SELECTORS.md#过滤前有几行)，从仓库根目录运行。Go 依赖独立于 Python 服务。若已准备好依赖缓存，可用 `GOPROXY=off` 离线重建。

~~~bash
go -C experiments/tableprinter mod download
go -C experiments/tableprinter mod verify
tmp=$(mktemp -d)
go -C experiments/tableprinter run -mod=readonly . > "$tmp/printer.json"
cmp experiments/tableprinter/printer.json "$tmp/printer.json"
python -B -I -S scripts/table_column_controls.py --source /tmp/holmes-source --jq ./jq-linux-amd64 --printer "$tmp/printer.json" --out "$tmp/result.json"
python -m pytest -q tests/test_table_column_controls.py tests/test_table_selector_controls.py
~~~

12 次表格处理复用了 4 份合成输入。没有访问 API 服务器、读取集群配置或执行归档查询。该对照只测原始表格打印、固定脚本和本地复核逻辑，无法估计历史调查里目标键是否存在，也没有测实际模型的采纳率。

## 给补查加上整行筛选后，还看得到同一对象吗

在上面的 Python 实验命令后加 `--check-dispatch`，把 `--out` 指向新文件。原来的 `summary` 和 `cases` 仍统计 12 份表格回包。新增的 `dispatch` 部分复用这 12 份，另取 48 份有筛选的回包。20 组对照各有两次判断，分别看即将发出的删列请求和修列请求。两次都只提供先前的报错和待发消息。

- 4 组没有文本筛选，删列前均给出修正稿，参数与独立编写的 Go 模板逐项相同。4 组中有 2 组字段齐全，另 2 组仍显示缺值。
- 16 组有文本筛选，删列前都只提醒人工核对。表格脚本在打印后按整行匹配，原封不动地保留筛选表达式并不能保证选中同一对象。
- 已经改好列的 20 次待发请求都没有收到重复建议。

| 固定筛选的意图 | 从删列改成修列后，4 份输入的匹配对象变化 |
| --- | --- |
| 匹配待恢复的目标值 | 2 份从无行变为目标行，2 份缺键的仍无行 |
| 要求整行只有目标名称 | 4 份都失去目标行 |
| 匹配单独一行的另一个名称，或后面有空格的目标名称 | 4 份都从另一个对象换成目标，行数始终为 1 |
| 只匹配目标名称前缀 | 4 份仍是原对象 |

例如服务列表上，`^internal$|^frontend +` 在名称列表里只匹配 internal，恢复端口和选择器后只匹配 frontend。实验逐行核对固定输入的预期内容、计数和表头，随后比较名称。固定样例刻意覆盖不同方向的变化，不能据此推算真实请求中对象变更的比例。实验只运行脚本内置的筛选，从不向 Bash 传入轨迹或模型提供的参数。

~~~bash
python -m pytest -q tests/test_table_dispatch_controls.py
~~~
