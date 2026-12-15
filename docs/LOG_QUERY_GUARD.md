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
