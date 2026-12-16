# Holmes 日志查询防错实验 v1

[技能正文](../holmes/skills/log-query-guard-v1/fetch-pod-logs-guard-v1/SKILL.md)只说明 `fetch_pod_logs` 的调用方式。默认不加载，不改工具、v4 提示、原 SOP 或历史评分。未验证模型是否会采纳，也没有据此调整任何诊断。

## 下一轮怎么开

在已有 `holmes_batch.py` 或 `holmes_pilot.py` 参数中使用下表的一项。使用 `Run-Laptop.ps1` 时改为 `-Skills`，将逗号分隔的值作为一个带引号的字符串。两组沿用同一套 v4、`--metrics`、模型、步数、学习题、噪声和重复计划，使用各自的新 tag 或输出文件。

| 组别 | 参数 |
| --- | --- |
| 原 SOP | `--skills holmes/skills/svc-sop-v0-metrics` |
| 原 SOP 加防错说明 | `--skills holmes/skills/svc-sop-v0-metrics,holmes/skills/log-query-guard-v1` |

传入 `--skills` 会覆盖进程的 `CUSTOM_SKILL_PATHS`，因此两组都要显式传原目录。省略参数时 pilot 会继承环境里已有的路径。不要给两个组都传包含多个版本的上级目录。回退时去掉新增目录即可。

[固定版本](../docker/runner.Dockerfile)的 [Holmes 配置](https://github.com/HolmesGPT/holmesgpt/blob/27c623e/holmes/config.py)按逗号拆分路径。v4 保留 [time_skills](https://github.com/HolmesGPT/holmesgpt/blob/27c623e/holmes/core/prompt.py)，[用户提示模板](https://github.com/HolmesGPT/holmesgpt/blob/27c623e/holmes/plugins/prompts/base_user_prompt.jinja2)会展示技能名与摘要。摘要已经包含最短提醒。模型自行决定是否调用 [fetch_skill](https://github.com/HolmesGPT/holmesgpt/blob/27c623e/holmes/plugins/toolsets/skills/skills_fetcher.py) 读取正文，不能强制执行。

## 怎么判断效果

- 看第一次日志查询前是否已收到 `fetch_skill` 对 `fetch-pod-logs-guard-v1` 的成功返回。与日志请求同轮发出的获取请求，正文最早下一轮才可见。批次记录里的 `skills_fetched` 只能确认发起过调用。单独记录未查日志的运行，保留所有运行做组间比较。
- 按 [工具定义](https://github.com/HolmesGPT/holmesgpt/blob/27c623e/holmes/plugins/toolsets/logging_utils/logging_api.py) 和 [过滤实现](https://github.com/HolmesGPT/holmesgpt/blob/27c623e/holmes/plugins/toolsets/kubernetes_logs.py)，筛选字段的字符串 `"null"` 会匹配或排除这段文字。明确要求查这段文字的请求保留原值。按有日志调用的运行统计疑似误填，人工区分有意查询和无法判断的情况。无匹配、失败、没有日志分开记。
- 结合[轨迹复核](TRAJECTORY_REVIEW.md)，看误填后是否在看到返回的下一轮修正并拿到日志。自动对照仅认其他参数相同且一个误填值改为 JSON 空值的成功重查。省略可选字段也可能有效，但不会命中这个严格对照。相对窗口会移动，重查成功不足以归因。
- 先用学习题做小规模对照。预先确定费用上限和判分规则，报告平均通过率、几遍全对的题数、每答对一次的 token 用量，同时报告额外调用和成本。技能被读取或错误参数变少都不能单独证明诊断改善。

## 离线验证

```sh
python -m pytest -q tests/test_log_query_guard.py
```

该测试用合成输入运行 batch 和 pilot 的参数处理，在启动 Holmes 之前截获命令。验证两组仅技能路径不同，另检查技能摘要、JSON 示例和工具配置。它不读取题库、个人配置或令牌，不调用集群或模型。

另有可选的上游集成验证。在已安装固定版 HolmesGPT 与 pytest 的隔离环境运行 `python tests/test_log_query_guard.py`。也可以在只安装了 `requirements-dev.txt` 和 Pydantic 2 的隔离环境中，把下列四个 [27c623e 源文件](https://github.com/HolmesGPT/holmesgpt/tree/27c623e/holmes)按原路径放在一个临时目录，将该目录加入 `PYTHONPATH` 后运行同一命令。该入口缺依赖会失败，不会降级成模拟加载。

- `holmes/plugins/skills/__init__.py`
- `holmes/plugins/skills/skill_loader.py`
- `holmes/utils/global_instructions.py`
- `holmes/plugins/prompts/base_user_prompt.jinja2`

该入口将 pilot 输出的路径交给上游目录加载器，渲染用户提示，再从磁盘复读正文。四文件环境实测自定义技能从 12 个变为 13 个，提示只增加摘要，正文能按技能名读出。完整安装还可能包含内置技能。该检查没有运行模型或调用真实工具。

## 空页在哪一步归零

[生成本地复核批次](TRAJECTORY_REVIEW.md)后，打开 `local/stages.md`，按调用编号查看工具实际做过的筛选。只依赖已返回的统计，不需要安装 Holmes。统计范围是这一次工具取得的输入，不能据此判断 Pod 是否还保存其他日志。

[固定版筛选函数](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes_logs.py#L677-L791)先要求包含指定文本，再排除命中另一条件的行，然后检查时间，最后截取展示行数。页尾 `Matched` 在时间筛选**之前**计数，`Remaining` 已经过了时间筛选。没有容器时间戳的行可能保留，查到一行不能单独证明它在时间窗内。

24 份 FL 学习记录的 546 次日志调用中，116 次返回 `no_data`，分布于 23 份记录。另有 14 次错误，不计作空页。116 页的起始行数均为正数，8 页涉及多个容器，只看总数。

| 首次归零的步骤 | 页数 | 读法 |
| --- | ---: | --- |
| 包含条件 | 59 | 在这批输入中没找到检索词。仅修改时间筛选不会令已有行命中 |
| 排除条件 | 1 | FL05-r1 #15 的 18 行里 16 行命中，16 行又被排除 |
| 时间筛选 | 56 | 37 页的工具提示称该 Pod 没有日志，另 19 页称没有日志匹配。实际都有文本筛选后留下的行 |

FL02-r1 #40 是一个值得看的反例。输入 10,552 行，包含条件匹配 43 行，排除字符串 null 删除 0 行。43 行都在时间过滤时被去掉。此时只清空排除字段不会找回任何一行。11 次只在排除字段使用字符串 null 的空页里，7 次该条件没有删除行，另 4 次删过行，无法仅靠统计断言删掉的行是否在窗内。

还有一种问题无需等时间戳返回就能发现。FL03-r1 #26、FL05-r1 #13 和 #15、FL09-r3 #13 把包含和排除条件同时设为相同字符串。任一行都会被至少一步过滤掉，即使改时间窗或增加上限也不会返回内容。先核对是否真要检索这个词。以上结果只描述查询，不推断意图、根因或评分。

### 只去掉一个条件，会多看到多少行

表格最后三列按**固定输入**估算显示上限之前的行数。假设每行是否符合两个文本条件及时间条件彼此独立取值，明确相同的两个文本条件例外。工具没统计被提前丢弃的行能否通过剩余步骤，所以结果可能是范围。

- 去掉包含条件，最多恢复起始行数减去包含命中数。
- 去掉排除条件，最多恢复被排除的行数。
- 去掉时间条件，恰好恢复包含命中数减去被排除数。没有开启包含筛选时，命中数用输入行数。
- 如果真实重查会改变原始日志、时钟或取数范围，以上范围就不适用于新查询。

[合成重放](../scripts/log_stages_repro.py)用固定版本的获取、过滤和页脚生成函数执行 12 组场景，共 38 次本地模拟查询。[读取程序](../triage/log_stages.py)逐页交叉核对计数，并检查单项干预是否落在对应范围。另有独立枚举测试，覆盖 0 至 4 行的所有布尔组合。

两组反事实对照的可见空页完全相同。都是输入 3 行，包含命中 2 行，排除 1 行，时间再去掉 1 行。两组日志内容与时间的各自集合相同，只改变哪一行对应哪个时间。去掉排除条件分别能找回 1 行和 0 行，去掉包含条件正好相反。保留范围可以避免把某个猜测写成确定结论。

~~~sh
python -m pytest -q tests/test_log_stages.py tests/test_log_stage_bounds.py tests/test_log_stages_repro.py
python scripts/log_stages_repro.py --installed
~~~

第二条需固定版本 Holmes，也可传 `--source` 和[本地源码根目录](LOG_WINDOW_REPRO.md)。真实页要求消息、参数回显、Pod 和命名空间一致，数量格式、比例、顺序及剩余行数能互相核对。遇到未知格式或工具改用子串匹配时跳过。不会补写匿名轨迹。

## 如果一次改了多个参数

上面的单项对照回答“只移除某个条件会怎样”。[多项对照](../triage/log_retry_bounds.py)可以直接检查准备发出的下一条查询。它只计算**上次工具实际取得的同一批行**，结果是截取展示上限前的行数范围。两次必须是同一命名空间和同名 Pod 的完整参数，使用同一筛选实现。这里既不读取日志原文，也不执行传入的正则。

例如 5 行输入中有 3 行含 `error`，其中 1 行又含 `null` 被排除，剩余 2 行都在时间筛选时被去掉。新查询取消时间筛选，再按表格改文本条件。

| 新包含条件 | 新排除条件 | 可保留的行数 | 理由 |
| --- | --- | ---: | --- |
| null | 关闭 | 1–3 | 已知被排除那行含 null，原本没命中 error 的两行也可能含 null |
| null | error | 0–2 | 原来命中 error 的三行都过不了新排除条件 |
| error 或 null | null | 2 | 新增命中的 null 行一定也会被排除 |
| error | err | 0 | 任何含 error 的行也都含 err，改时间也没用 |

表中 `null` 指文本，关闭条件才使用 JSON 空值。分析器把原输入拆成三部分，分别为未命中包含、命中后被排除和最后在时间筛选被去掉的行。每部分只要存在一条符合前一页统计、在新查询仍能保留的行，就把该部分计入上界。所有可行的行都会保留才计入下界。空页计数自相矛盾时不估计。

- 忽略大小写的简单文字串支持最多 16 个竖线分隔的备选词，每词至多 64 个字符。每个需命中的条件至少要有一个不包含任何禁用词的备选词。用词表外的字符隔开这些备选词，就能构造一条满足该组合的合成行。复杂表达式只复用完全相等的条件，其他关系保留未知，范围可能偏宽。
- 两次相同的正时戳绝对窗，或新窗完全包含在旧窗中的整秒绝对窗，不能找回已在时间筛选丢弃的行。相对时间可能移动，改变小数秒边界也涉及工具精度，按未知处理。早先被文本条件剔除的行没有接受时间检查，不能推定其容器时间。缺少容器时间的行可以绕过时间检查。
- 新窗口覆盖旧窗外的时间点只说明有可能找回旧行。新取数可能滚动或增加日志，查询也可能被拒绝，范围不约束实际后续回包。仅改展示上限不会改变同一批行在前几步筛选后的数量。

[独立对照](../scripts/log_retry_controls.py)直接对 6 种合成文本与 9 种时刻（含缺失）逐行执行筛选，按旧空页计数归组，再枚举 0 至 4 行的组合。18,144 对查询对应 306,432 组可达的旧空页条件，174,726 组能确定唯一行数。其余 131,706 组保留范围。两端和区间内每个整数均与枚举相符。这里的正确性只限此次合成域，不能换算成在线诊断准确率。

~~~powershell
python scripts/log_retry_controls.py --out .\log-retry-controls.json
python -m pytest -q tests/test_log_retry_bounds.py tests/test_log_retry_controls.py
~~~
