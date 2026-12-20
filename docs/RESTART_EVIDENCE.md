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

## 已恢复的辅助容器不应决定去查上一次运行

[六组本地对照](../tests/sop_container_branch.py)每组都是两个客户端和两种声明、状态顺序，共 8 个排列。基线为 de0f9a8e，日志已绑定客户端。保留当前 ConnectionError 和 Redis 地址覆盖。对有历史页的样本保留同一个 ValueError。计数为规则结论和代码 SOP 首轮证据的核对结果。

| 已知状态 | 原先 | 修正后 |
|---|---|---|
| 业务运行但未就绪，只有已恢复的辅助容器重启过，上次业务日志不存在 | 8 次待查 | 8 次取当前连接错误并指向地址覆盖 |
| 同上，注入矛盾的旧业务日志页 | 8 次指向旧配置错误 | 8 次取当前连接错误并指向地址覆盖 |
| 业务自身处于崩溃退避 | 8 次依据业务上次日志判断启动配置错误 | 同样保留 8 次 |
| 辅助容器仍崩溃、两者都崩溃、只有辅助容器过去重启而当前全就绪 | 24 次据旧业务页归因 | 24 次保留状态，暂缓单因判断 |

零重启却提供旧页是故意制造的矛盾回执，用于检查是否会选错历史。双崩溃组暂缓可能损失有效的局部解释，不当作改对 8 次。辅助容器异常时仍需逐容器排查。工作负载间和副本间也检查历史是否挤掉当前异常。镜像、挂载、业务容器独立 OOM 证据另有验证。

首次偏离在选择 crash 或 not_ready 的分支，早于调用 get_logs。修正理由记在 log_selection 事件。当前业务未就绪组规则仍 4 次工具读取。代码 SOP 看见依赖报错后按原有逻辑继续查 Redis，从 4 次工具变成 8 次、模拟命令从 4 条变成 9 条，其中服务工具读两个资源。三组暂缓只读 3 次。对模型仅用固定回复核对输入和提交拦截，覆盖自由调查后的提交，不代表线上模型成功率。执行 `python -B -m pytest tests/test_sop_container_branch.py tests/test_sop_oom.py`。

## 自由排查重查同一 Pod 可能换了容器

[固定请求回放](../tests/sop_log_dispatch.py)保留模型可见工具声明、原始请求、当前或上次实例、60 行上限和最终暂缓提交。文本排查先取得概览，代码 SOP 从业务未就绪分支转交自由调查。两者都调用原有工具循环，检验的是最后一条返回模型的消息。

在 753f0b87 上，来自业务和辅助的错误反向配对。默认注解指辅助或省略，再交换声明顺序，故意让默认目标在四种设置中有三种指向辅助。四组各 16 个排列，分别为文本和转交、当前和上次。改前每组只有 4 个排列取回正确日志，改后每组 16 个。若只统计模型收到多少条连接错误，两边都是 32/64，看不到归属错误。

修正只使用先前已返回的同命名空间概览，按唯一 Pod、角色、控制器与状态核对。工具调度记录 log_target 和实际参数，原始意图不变。改前共 96 次该 Pod 日志读取，改后 80 次。16 次转交重查当前页命中已验证缓存，仍按重复调用计数。上次实例从不复用当前页。两种原先依赖单容器的复核器排除不同来源的回执。

无适用概览时仍沿用默认行为，已知多容器却有冲突时报告缺口。脚本使用 FakeLLM 和本地假运行器，不能据此推算真实请求分布、回答准确率或集群开销。执行 `python -B -m pytest tests/test_sop_log_dispatch.py`。

## 用真实 kubectl 检查模拟假设

[本机客户端集成对照](../tests/kubectl_log_replay.py)用 kubectl v1.36.1 Windows 版，临时空配置和目录，固定回环 API 地址，检查实际 GET 的目标及参数。没有访问现有集群。对应源码为[容器选择](https://github.com/kubernetes/kubernetes/blob/v1.36.1/staging/src/k8s.io/kubectl/pkg/polymorphichelpers/logsforobject.go#L83-L118)和[按流读取](https://github.com/kubernetes/kubernetes/blob/v1.36.1/staging/src/k8s.io/kubectl/pkg/cmd/logs/logs.go#L396-L414)。

* 单独查询时切换两种声明顺序、两种状态顺序、四种注解、当前或上次实例。32 个默认查询各有 16 个读到业务或辅助。另 32 个指定 worker 的查询均只读到 worker。
* 模拟[项目固定的 HolmesGPT 读取命令](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes_logs.py#L227-L270)，使用全部容器、时间戳、前缀和合并输出通道。全部流可用时 4/4 成功。一侧历史请求固定返回 BadRequest，另一侧有效。单独指定有效侧 4/4 成功，合并读取 16/16 非零退出。其中 9 次已输出有效侧，7 次在读取它之前失败。各组交换容器顺序与故障侧，每组重复 4 次。遍历顺序没有保证，9 与 7 是一次观测，不能写成固定期望。
* 加 ignore-errors 的 16 次均以零退出，输出包含有效行和错误信息。直接忽略错误会让读取状态不清晰。

缺少历史的响应是模拟条件。客户端决定实际请求顺序与输出。这里没有验证 kubelet 保留时长、真实故障分布或模型反应。可运行 `python -B -I -S -X utf8 tests/kubectl_log_replay.py <kubectl绝对路径>`。普通单元测试只检查模拟器，不需要 kubectl。

## 两个不同的调查过程会生成完全相同的工具结果

[固定 HolmesGPT 回放](../tests/holmes_log_sources.py)使用同一临时 API、真实 kubectl 进程输出、固定时钟和查询参数。按三份文件的 SHA-256 核验[读取代码](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes_logs.py#L221-L270)及[合并、过滤和显示](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes_logs.py#L93-L213)。固定版的进程接口只能消费预录结果。没有执行完整 Agent、访问实际集群或调用模型。

| 配对 | 完整返回字段相同 | 直接影响 |
|---|---:|---|
| 一侧缺历史致整个历史请求失败，另一侧本有历史行。对照为历史请求成功但无行 | 12/12 | 当前页有行的 8 对均返回 success。其余 4 对均返回 no_data 并称该 Pod 未找到日志。全部返回码为 0 |
| 当前和历史各只出一条日志。两行来自不同容器，对照为同一容器。行文字和时间固定 | 4/4 | 均无容器名前缀，也无多容器标记 |

每个读取失败对照另设成功读到历史行的阳性控制，12/12 能显示。单次读取里有两容器出行时，4/4 正确带前缀。这把问题分别定位到非零状态下整路舍弃，以及两路各自判断是否为多容器再取逻辑或。只看到最终工具结果时，这些例子无法靠重写提示词区分。需在合并前保留读取状态或核对来源。不能据此断言所有历史记录有误。

普通测试验证替身命令白名单和源文件锁定。集成复现需要 pydantic 2、python-dateutil 和固定源码，在仓库根目录设置 PYTHONPATH 指向根目录，再执行 `python -B -X utf8 tests/holmes_log_sources.py <kubectl绝对路径> <Holmes源码根目录>`。
