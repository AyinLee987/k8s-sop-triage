# 重启证据能覆盖哪些容器

## 只取第一项的表格查询

[Pod API](https://kubernetes.io/docs/reference/kubernetes-api/core/pod-v1/)把 `restartCount` 定义在单个容器状态上。节点重启等情况可让计数重置。普通容器和初始化容器的状态分列。[固定版 kubelet](https://github.com/kubernetes/kubernetes/blob/v1.33.0/pkg/kubelet/kubelet_pods.go#L2350-L2361)对普通容器状态按[名称排序](https://github.com/kubernetes/kubernetes/blob/v1.33.0/pkg/kubelet/types/types.go)。若 Pod 的普通容器依次声明为 `server` 和 `log-shipper`，返回状态时后者可以排在前面。同一行的 `spec.containers[0].image` 和 `status.containerStatuses[0].restartCount` 可能对应不同容器。

[Holmes 表格工具](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes.yaml)执行 kubectl 自定义列。[复查](../tests/restart_scope_replay.py)使用两套固定历史，核对调用、回显、存档、查询范围、列头与单元格。只报告汇总。63 条轨迹里有 60 条返回过可核验的重启列。67 次目标命名空间 Pod 表格查询中，65 次非空，1 次空，1 次返回选择器错误。

| 普通容器重启列 | 非空表格 | Pod 行 | 同时返回多个计数的行 |
|---|---:|---:|---:|
| 仅第一项 | 53 | 717 | 0 |
| 所有已返回的普通容器状态 | 9 | 125 | 6 |

这些计数全部为零。62 张表均未在同次查询返回状态中的容器名，16 张首项表还取了首个声明容器的镜像或资源。查第一项可以用于初筛，单凭这一步无法判定 Agent 犯错。

## 后续日志里哪些 Pod 出现多容器标记

1,387 次日志调用中能核对 1,318 页。56 条轨迹合计 164 页标示多容器。只统计发起该页之前已返回的同命名空间同名 Pod 表格，不把同批工具当成已知结果。

| 日志来源 | 只见首项 | 曾见全部普通状态列 | 未找到匹配重启列 |
|---|---:|---:|---:|
| 业务服务 | 69 | 18 | 5 |
| 压测服务 | 68 | 4 | 0 |

这里的单位是页，重复读取也分别计数。表与日志的同名匹配无法保证 UID 和观察时点相同。多容器日志可含初始化容器，`[*]` 也不能证明初始化容器未重启。此处没有检查其他工具是否另行补证。执行 `python -B -I -S -X utf8 tests/restart_scope_replay.py` 可复测。

## 报告把范围写到了哪里

[逐份复查](../tests/restart_report_replay.py)只使用固定的 24 份学习调查。其中 20 份能核实正式报告，4 份弃权。没有读取另 38 份试跑的模型正文，也没有把工具回放为方便计算而填的空结论当成原回答。

20 份报告中，16 份对应的 Pod 表格重启列仅取了第一项。人工查看原句后，在同批材料中复查明确写出所有 Pod 或 15 个 Pod 的 `restartCount` 为 0 的表述，找到 10 份。每份都只显示了 15 个 Pod 的首个普通容器状态计数，各为 0。10 份中都有至少一个同名业务 Pod 的日志带多容器标记。

- 4 份另有 Pod 声明的普通容器名，`server` 后面还有 `log-shipper`。
- 1 份另有状态中的容器名，`log-shipper` 排在 `server` 前面。这次取了镜像和启动时间，没有取重启数。
- 5 份仅凭多容器日志标记无法细分普通与初始化容器。
- 另有一次查询返回 4 个其他 Pod 的容器重启数，没有覆盖上述同名多容器业务 Pod。

例如一条调查的第 3 次工具调用只查首项，第 29 次查到 15 个同名 Pod 的容器列表。其中一个有两个普通容器。后者没有补齐前者缺少的重启计数。报告若写成“查到的 15 个 Pod 的第一项容器状态均为 0，其余容器未核实”，就能清楚交代证据范围。

这是同一批样本上的探索性筛查，匹配表达式仅覆盖已检查的中文说法。可以定位需要补证的查询和过宽的报告表述，不能证明另一个容器实际重启、原诊断错误，或模型只根据该表得出结论。也不能把多个时间点同名对象视为同一 UID。执行 `python -B -I -S -X utf8 tests/restart_report_replay.py` 输出汇总。

## 本地 SOP 误把辅助容器的变量归给客户端

这是另一条本地实验路径，使用 API、worker、Redis 的测试命名空间，不能用 Boutique 历史里的比例估算误报。Kubernetes 的 [env 和 envFrom](https://kubernetes.io/docs/tasks/inject-data-application/define-environment-variable-container/) 按容器设置。原规则和发给模型的依赖摘要却把所有容器的直接赋值汇总在一起。

[对照](../tests/sop_container_replay.py)固定业务容器的连接或认证错误，只变更 Redis 主机、端口或密码的配置归属。每组为两个客户端、三种配置、两种声明顺序、两种状态顺序。两组均用本地假集群和固定模型回复。未读取真实密码。

| 配置位置 | 规则判定业务容器覆盖，改前 | 改后 | 模型输入的覆盖摘要，改前 | 改后 |
|---|---:|---:|---:|---:|
| 只在辅助容器 | 24/24 | 0/24 | 24/24 | 0/24 |
| 只在业务容器 | 24/24 | 24/24 | 24/24 | 24/24 |

[核验函数](../triage/agents/sop_steps.py)按命名空间、Deployment 及唯一同名客户端容器提取直接赋值。模板缺失、截断或身份冲突时标为未知。多容器模板中找不到直接覆盖，也不因此判定 Secret 发生轮换。辅助容器组的规则结果全部为待查，仍需查明业务连接错误的原因。模型侧只查输入摘要，不衡量真实回答。模板也无法证明已运行 Pod 的生效配置。执行 `python -B -m pytest tests/test_sop_container.py`。

## 业务报错能否被默认日志遮住

[kubectl v1.33.0](https://github.com/kubernetes/kubernetes/blob/v1.33.0/staging/src/k8s.io/kubectl/pkg/polymorphichelpers/logsforobject.go) 在未指定容器时可按默认注解或声明顺序选流。[指定 -c](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_logs/) 可以固定目标。[本地对照](../tests/sop_container_logs.py)保留同一业务模板中的 REDIS_HOST 覆盖，只互换正常行和 ConnectionError 的来源。两客户端各自切换声明和状态顺序各两种、注解三种，合计每组 24 个排列。假运行器按命令行分发日志。

| 错误来源 | 规则据此指向客户端，改前 → 改后 | 代码 SOP 送入模型的连接错误，改前 → 改后 |
|---|---:|---:|
| 业务容器 | 12 → 24 | 12 → 24 |
| 辅助容器 | 12 → 0 | 12 → 0 |

这是同一配置下的来源干预。它验证证据有没有串用，不能由此判定配置本身是否生效。每组改后仍只查该 Pod 一次。规则和代码 SOP 固定采样核对已声明和已上报的唯一业务容器、所属工作负载及日志回执。身份不明或裁剪后不可核实时留下缺口。受单容器前提限制的旧副本和第四个 worker 补查在可能选错流时不再取默认日志。

容器字段记录请求选择，不能证明两次请求间 Pod 的 UID 没有更换。这里没有改变文本 Agent 或自由调查的工具声明，没有评估模型回答。执行 `python -B -m pytest tests/test_sop_container_logs.py`。
