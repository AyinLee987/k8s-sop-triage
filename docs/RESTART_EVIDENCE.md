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
