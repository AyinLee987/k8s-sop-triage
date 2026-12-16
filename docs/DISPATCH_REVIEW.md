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
| [日志筛选](LOG_RETRIES.md) | 所有受支持的包含分支都会被排除，或补引号后仍会冲突 | 确认哪些行要保留 |
| [空页重试](LOG_RETRIES.md) | 在上次可独立核验的空页上推算，换成这组条件最多仍能留下零行 | 检查时间窗、筛选条件和日志是否更新 |
| [表格删列](TABLE_COLUMNS.md) | 同范围报错后正要删去问题列 | 查看保留所需列的改法。有整行筛选或容器下标风险时只提示核对 |
| [EndpointSlice](ENDPOINT_DISPATCH.md) | 最近同范围、同筛选的回包支持复核 | 检查地址、就绪、端口和长度单位。仅在满足严格复发条件时预览地址改法 |

两类日志提醒重合时优先展示无需假设旧快照不变的筛选冲突，保留先前空页编号。同一批的请求不能把彼此尚未返回的内容当作证据。同批里已经有相同的修正查询时，对应候选会被抑制。

## 学习记录上的核对

逐轮截断 24 份 FL 原记录，共有 451 轮发出 898 个请求，另有 24 轮最终答复。检查覆盖 15 个请求，来自 7 份调查。8 个日志提醒由 4 个互斥条件和 5 个零上界重试合并，其中重叠 1 个。其余为 1 个表格请求和 6 个 EndpointSlice 请求。2 个可预览的建议分别来自 FL04-r3 的第 36 个请求和 FL07-r2 的第 57 个请求，对应归档 #35、#56。

先在前缀上确定建议，再按调用 ID 映射到存档，与独立的各项检查核对。15 个请求中有 10 个的归档位置与发出顺序不同。替换所有非工具消息正文不改变这些输出。比较范围只包括原轨迹上的机会，无法推断采纳后的模型行为、根因命中率或净费用。

~~~bash
python -m pytest -q tests/test_dispatch_review.py tests/test_dispatch_review_mixed.py tests/test_dispatch_review_cli.py tests/test_dispatch_review_runs.py
~~~
