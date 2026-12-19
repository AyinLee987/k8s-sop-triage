# 表格查询里三个不同位置的 null

假设一条表格请求同时发送了三个值为字符串 `null` 的参数。先判断哪一个参数导致请求失败，再考虑去掉某个限制会多查到哪些对象。

| 参数 | 固定实验里发生的事 | 下一步 |
| --- | --- | --- |
| field_selector | 字段选择器解析失败，后续文本筛选还没有机会生效 | 先确认期待按哪个字段、哪个值筛选。如果确实不需要字段限制，单独去掉这一项 |
| label_selector | 只匹配带有名为 null 的标签键的对象。标签值为空串也会匹配 | 核实是否确实需要该标签。移去此条件会改变资源集合 |
| filter_pattern | 在表头以外的每一行中进行区分大小写的文本匹配。nullable 能命中，NULL 没有命中 | 确认是否要查这段文字。看不到行不能据此判断没有资源 |

Kubernetes 的[字段选择器](https://kubernetes.io/docs/concepts/overview/working-with-objects/field-selectors/#supported-operators)与[标签选择器](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/#set-based-requirement)支持不同的条件。这里仅讨论完整参数恰好是四个小写字母的情形。字段等值条件 `metadata.name=null` 和标签等值条件 `tier=null` 在本实验中都可以解析，不能仅根据是否出现这四个字母建议移除。

## 先看选择器如何改变匹配对象

[Go 测试](../experiments/kubequery/selectors_test.go)固定使用 Kubernetes apimachinery v0.36.1 的两个解析器，逐个断言命中的对象。四个合成对象中有两个带名为 null 的标签。只清空字段选择器时匹配这两个，同时清空字段和标签选择器时匹配全部四个。在另一组不带该键的两个对象中，只清空字段选择器匹配零个，同时清空才得到两个。解析失败和零匹配分别记录。

该试验只调用选择器库。对象为手写字段和标签集合，未检查某种资源在特定 API 服务器上支持哪些字段，也没有推断历史集群的版本。

~~~powershell
Set-Location experiments/kubequery
go mod download
go mod verify
go test -count=1 -mod=readonly -v ./...
~~~

## 过滤前有几行

[固定版 Holmes 表格工具](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes.yaml#L302-L403)将三个可选参数渲染出的 None 转为空串，字符串 null 会保留。表格返回后才执行文本筛选。[隔离实验](../scripts/table_selector_controls.py)从已校验的本机文件中提取这一段脚本。只替换固定参数位，在临时目录内用 Bash 函数模拟资源列表，命令搜索路径只含所需工具和已核对的 jq，没有集群客户端。夹具按上一节的选择器结果给定数据，另外检查脚本实际传给模拟函数的每个参数。它没有运行模型或完整的上游模板渲染器。

三个参数分别取 JSON 空值对应的 None、空串和字符串 null，共 27 种组合。9 次触发模拟的字段选择器报错。所有组合合计在文本筛选前有 60 行，筛选后有 56 行。重复使用相同对象，行数不代表独立资源数。

再安排三组补查，每组只切换一次文本过滤条件。

| 手写数据行 | 按 null 过滤 | 去掉文本过滤 |
| --- | ---: | ---: |
| 只有表头 | 0 | 0 |
| 两行都不含小写的 null，其中一行含大写 NULL | 0 | 2 |
| 一行含 nullable | 1 | 1 |

前两组在过滤时返回的完整 JSON 相同。需要原始输入或额外对照才能区分。生产环境重查也可能遇到资源变化，不能仅凭晚一次查询就还原先前的列表。

在 Linux 下从仓库根目录运行。使用本机已有的[固定版本源码](LOG_ARGUMENTS.md)与[核对过的 jq 1.8.1](ENDPOINT_QUERIES.md#本地复现)。脚本只接受指定源码树中的原始文件和已知版本的可执行文件，拒绝覆盖输出。

~~~bash
python3 -B -I -S scripts/table_selector_controls.py --source /tmp/holmes-source --jq ./jq-linux-amd64 --out ./table-controls.json
~~~

本实验不读取排障记录。运行 `python -m pytest -q tests/test_table_selector_controls.py` 可在不使用 Bash、jq 或上游源码的情况下检查校验逻辑。

## 在已有诊断里核对后续返回

运行[私有工具清单](TOOL_LOCALIZATION.md#在私有复核包中跟进工具错误)时，`--tool-checks` 也会生成 `local/table_literals.md` 和对应调查中的 `table_literals.json`。只列已核验的选择器报错和需要确认文本条件的空表。这个补充清单与首错候选分开统计。目录内没有对应项目时，不生成文件或新增摘要计数。

[检查器](../triage/table_literals.py)只处理可完整对齐的调查。只看 boutique 命名空间、明确回显参数、可见回包与归档一致且没有附注的表格。逐一核对请求与出现问题的字段，要求参数完整等于小写字符串 `null`。不对历史参数求值，不运行存档中的表达式。

对照必须是报错或空表可见后，才发出的同资源类型、同命名空间查询。只允许清除原本值为字符串 null 的条件，原值是 JSON 空值或空串的选填项视为未设置。选择器报错必须清除相应的字段选择器，空表则必须清除原文本条件。列定义变化单列。只有列定义完全相同、清除了原文本条件且每项为单行时，才计算后续可见行中含小写 null 的行数。

下表采用归档编号。FL09-r2 的两批在归档中都与发出顺序相反，见[两种编号对照](DECISION_DRIFT.md#第-858-阶段--同轮两个选择器报错后查的两张表怎样对应)。

| 调查与归档调用 | 首次看到的结果 | 后续对照 |
| --- | --- | --- |
| FL09-r2 #3 | 字段选择器报错，同时有文本筛选 | #5 清空两个条件，15 行，但也更换了列，无法按原列对照 |
| FL09-r2 #4 | 选择器报错，字段、标签和文本条件均为字符串 null | #6 清空三个条件，列定义未变。返回 15 行，含小写 null 的有 0 行 |
| FL05-r1 #5、#7，FL05-r2 #2，FL10-r2 #23 | 有文本条件的空表，无选择器报错 | 没有可核验的非空对照 |

这 4 份调查的 6 次调用中，只有 2 次选择器报错已在原有工具错误清单中。4 次空表是独立线索，无法证明当时有行被过滤掉。#6 的结果说明如果把同一文本限制用于这批后来显示的行，将不保留任何一行。#4 当时还遇到了选择器错误，无法从 #6 推算 #4 的原始行数、资源状态或主诉原因。
