# 修复循环与锚定试验的失败处理

适用于 `Run-Laptop.ps1 -Action loop`、`-Action anchoring` 和对应的 [holmes_loop.py](../scripts/holmes_loop.py)、[anchoring_pilot.py](../scripts/anchoring_pilot.py)。

每次调用 Holmes 都有独立的临时输出目录。只读取本次的常规 JSON 文件。超时、进程退出异常、模型报告错误、空答案、重复键、非法计数、工具记录格式错误或明确截断均使本批停止。即使返回文本中包含完整的修复计划，也不执行其中的操作或继续付费复核。故障重置和修复循环原有的恢复步骤仍会尝试。

- 模型调用失败返回 1。修复循环中清理异常返回 2，优先于其他失败。验证失败仍返回 3，详见[循环验收与撤销](LOOP_SAFETY.md)。
- 失败记录只保留错误类别、阶段信息和可核实的用量。看到 `usage_incomplete=true` 时，`total_tokens` 是已知小计。超时或进程中断可能已经产生费用，重跑前请核对用量与环境状态。
- `m5` 的复核者遇到正常返回但空白或达到长度上限的文本，仍最多试两次。传输和服务异常不自动重试。资深复核者须在末尾明确给出 `accept` 或 `reinvestigate`，无法解析时停止。失败的第二阶段不会把初稿发布为最终答案。

## 重跑与续跑

同一标签的命令互斥运行。修复循环重复运行同一场景会发起新试验。旧摘要及对应轮次移入同一标签下的 `previous-<场景>-<随机后缀>`，保留原文件名。

锚定试验在启动前检查整批输出路径。成功记录核对场景、实验组、重复编号、模型、技能目录、步数、指标设置、等待时间和最终答案摘要后可以跳过。技能目录内容变化请换标签。发现遗留的初稿、复查输出、失败记录、旧版无摘要记录或 `pending.json` 时，不会自动再启动同一批。先检查上次用量及故障重置情况，再用新标签安排尚需运行的场次。

## 技能与题目范围

直接运行 `holmes_pilot.py` 或 `holmes_loop.py` 时，省略 `--skills` 会沿用环境中的 `CUSTOM_SKILL_PATHS`。传入 `--skills ""` 会从子进程环境移除该变量，保留 Holmes 内建技能。批处理默认把空值传给 pilot。HTTP 服务仍默认使用 `holmes/skills/svc-sop-v0-metrics`，显式空值才清除自定义路径。非空列表按传入顺序替换继承路径。

单跑 pilot 遇到 `split=holdout` 或第三版及以后题库的 `pool=test` 时，须显式传入 `--allow-test`。正式批处理通过 `--finalize` 转交该授权。修复循环会在首场开始前检查整份列表，只接受 Online Boutique 场景，并拒绝上述受保护题目。

## 离线验证

`python -m pytest tests/test_pilot_failures.py tests/test_skill_environment.py` 使用临时目录、合成场景和进程替身，覆盖失败停批、同名重跑、成本记录、复核决策、中断恢复、技能选择和题目范围。无需模型、集群或题库。
