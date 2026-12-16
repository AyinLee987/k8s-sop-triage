# 表格有结果时，还能看到原先要查的列吗

FL04-r3 的第 33 次调用在第 16 轮发出，第 17 轮看到列下标报错。第 35 次调用到第 18 轮能看到 12 行，资源、筛选条件和保留的三列均相同，却刚好少了第 4、5 列。那 12 行无法用来核对原先要查的端口号和 app 选择器。仍应查看这两列的修正建议。

## 三处可以具体定位的列问题

| 记录与调用 | 确认到的现象 | 建议 |
| --- | --- | --- |
| FL04-r3 #33 | 服务端口路径被当成数组下标。选择器列也有同类问题，在合成输入上单独解析会报错 | 端口列表逐项读端口号，直接读取 app 选择器。保留两列的位置和别名 |
| FL10-r3 #42 | EndpointSlice 的第 2 列将包含点号的标签键当成带引号的下标 | 转义键名中的点，保留完整服务标签键。看到标签后还需检查端点和就绪状态 |
| FL02-r3 #5 | 第 6 列读取第二个容器时，至少一处只有一个元素 | 先检查容器名称和每个容器各自的镜像。保留人工复核，不替换成第一项或整个列表 |

第一行的原报错只指向端口。另一个错误由独立解析发现，不能断定该次工具执行已走到第二列错误。标签修正不表示已经验证关联服务，服务自身的端口号也不能用作容器实际监听的证据。

## 在删列请求发出前提示

`triage.table_dispatch.plan(messages)` 接受截至当前助手发出批次为止的消息。无需原始工具归档、当前批次回包和最终报告。返回的 `summary` 只含位置、已知类别和建议类型。`params` 是仅供本地检查的修订稿，可能含私有值，不能直接对外展示。没有执行或自动改写任何请求。

- 只对同种资源、命名空间与完全相同的筛选条件做判断。最近一批同范围表格必须只有一次可核对的列报错。本次请求必须恰好等于删掉这些列并保留其他参数后的请求。
- 如果最新结果已经覆盖此前的错误、同一范围有多个并行候选、存在尚未完成的批次，或历史里已经请求过同一删列版或修正版，则不给出重复修订稿。
- 修订稿保留列顺序、别名和其余字段。文本条件会对渲染后的整行匹配，恢复列可能改变返回的行。存在非空文本筛选时只提示人工核对。指定容器的下标越界也只提示核实。

在 24 份学习记录中，57 批共 67 次表格查询，只有一次满足条件。在 FL04-r3 第 17 轮收到上一轮发出的第 33 个请求的错误后，第 36 个发出的请求准备删除原第 4、5 列。它在归档中位于 #35。先看当时的请求和错误即可给出保留端口、选择器的候选，然后才核对第 18 轮看到的 12 行。无法推断模型是否会采纳修改。

使用 [本地复核清单](TRAJECTORY_REVIEW.md) 的 `--review-queue` 可在对应记录中查看提醒。它不改变优先级，也不展示参数值。运行 `python -m pytest -q tests/test_table_dispatch.py tests/test_table_dispatch_queue.py` 核对合成前缀和本地清单。

## 如何复核

按[本地补查清单](TOOL_LOCALIZATION.md#在私有复核包中跟进工具错误)生成带 `--tool-checks` 的新批次，查看本地 `tool_checks.md`。机器可读的 `column_review.columns` 从 1 开始编号，和数组下标分开。只有完整、可见、有唯一对应关系的工具调用及回包才有资格参与。[建议生成器](../triage/table_columns.py)核对资源种类、完整错误、列顺序和其余简单路径。别名、筛选条件、命名空间和无关列全部保留。未覆盖的表达式仍走通用复核。

对错误可见之后发出的同类请求，只有参数完全等于以下两种变换之一、表头一致且返回非空时，才记录到 `column_review.later`。

- `dropped` 只去掉了问题列。保留预览或人工检查。
- `repaired` 列定义与修正稿一致。外层动作转为核实目标，检查单元格有无值、对象是否对应。这里没有按空格切分行来猜测单元格。

切换工具、另改筛选等情况不会建立这种对应关系。缺少对应关系时不能判断整次调查还没查到目标。表格对照不合入日志、端点字段的 10 条补查引用。对原来 11 个可预览、7 个人工核查、2 个需核实目标的调用重新生成清单后，前两项变为 13 和 5，需核实目标的仍有 2 个。没有运行历史查询或给修正稿打分。

## 为什么通配符也可能误导

[client-go v0.36.1 的本地测试](../experiments/kubequery/columns_test.go)使用内存对象，允许缺键。两个容器分别给出 A、B 两个镜像。三个容器中间一项缺少镜像时，通配符仍返回 A、B。第二个显示值在后一组来自第三个容器。这个缺键对象是刻意构造的解析器对照。不能推断真实工作负载也有同样的缺失。

同一测试还分别重现三次解析错误和一次求值越界。保留转义点能读到带点标签键。去掉转义在正常样本上丢失标签，在人为添加嵌套键的样本上读到干扰值。JSONPath 语法见 [Kubernetes 文档](https://kubernetes.io/docs/reference/kubectl/jsonpath/)。验证范围仅限该版本的 JSONPath 解析器，未验证原集群版本、表格渲染或传输过程。

~~~powershell
python -m pytest -q tests/test_table_columns.py tests/test_tool_checklist_columns.py tests/test_table_literals.py
go -C experiments/kubequery test -mod=readonly -count=1 -v ./...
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
