# CPU 故障题的本地定标

原始目标是选出能使 Boutique 变慢、同时 Pod 仍可用且业务容器不重启的 CPU 上限。脚本需要管理权限。以下验证全部用模拟资源，没有向真实集群发命令，也没有据此更新历史题目或成绩。

## 为什么要核对容器和写入

对 [旧脚本](https://github.com/AyinLee987/k8s-sop-triage/blob/6c7a3cbe/scripts/sweep_cpu_limit.py) 的内存假对象对照中，设值被拒但上一次 rollout 成功，依旧会做 8 次测量并返回成功。辅助容器显示就绪、重启 0 次时，业务容器可以同时未就绪、已重启 3 次。两个服务的首个测量被打断后，旧清理逻辑还会写入没测过的第二个服务。这里没有证据证明历史定标确实发生了这些情况。

[kubectl 的默认容器选择器](https://github.com/kubernetes/kubectl/blob/v0.36.1/pkg/cmd/set/set_resources.go#L86-L97)是通配符，[普通与初始化容器都会参与](https://github.com/kubernetes/kubectl/blob/v0.36.1/pkg/cmd/set/set_resources.go#L207-L209)。[rollout status](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_rollout/kubectl_rollout_status/) 默认还可能改为跟随新版本，单靠它无法证明这次设值成功。

## 条件写入和恢复

[校准模块](../triage/cpu_sweep.py)从当前 Deployment 读取实际 CPU limit 和 request。只接受仓库中固定的 Boutique 业务部署，按清单约定选择 server、redis 或 main。必须同时具备两个 CPU 值。状态变更通过 [JSON Patch 的测试条件](https://kubernetes.io/docs/reference/using-api/api-concepts/#updates-to-existing-resources)校验 UID、最新资源版本、代次、目标容器名和两项旧值，只替换指定容器的两项 CPU。

[更新部署注解也能推动代次前进](https://github.com/kubernetes/kubernetes/blob/v1.33.0/pkg/registry/apps/deployment/strategy.go#L110-L115)。等待后重新检查 UID 和完整 spec，允许这些元数据变化。只有仍与本次已确认变更相符时才恢复现场原值。无法确认写入、对象被替换、配置发生外部变化或恢复失败时，停止后续操作并报告原来两项 CPU。**看到 restore unconfirmed 时，请核实实际配置和滚动状态再重试。** 进程被强制结束、连接故障、并发修改均可能需要人工恢复。

在仓库根目录用 `python -B -I -S -X utf8 tests/cpu_sweep_wire.py --kubectl "$KUBECTL"` 复核。指定本机二进制绝对路径，使用临时配置、模拟 API 和假 rollout 等待。在副容器排在前面且含初始化容器的合成 Deployment 上，300m/50m → 25m/25m → 300m/50m，两次写入只作用于 server。资源版本 101 → 103 → 105，再次发送过期补丁被拒绝。该验证检查真实客户端发送的内容，API 的更新语义由测试替身模拟。

## 何时能把一行用于定标

`scripts/sweep_cpu_limit.py` 需要独立实验环境的管理员上下文，会真实修改资源。先核对 `ADMIN_CONTEXT` 和 kubeconfig。不要对生产集群运行。原命令的 `--services`、`--limits` 和 `--settle` 参数仍可用。

* 设值和 rollout 必须成功。核对 Deployment、活跃 ReplicaSet 与 Pod 的控制器 UID、活跃副本数、业务容器实际 CPU。探测前后再核对 Pod UID 及业务容器的运行时 ID 或启动时刻。不能确认时不接受本次结果。
* 只把 Pod 就绪、业务容器就绪且计数为零、8 次探测全部成功的行记为 `measured`。只有辅助容器的历史计数为正不会自动剔除。出现 `excluded` 不可把成功子集的中位数当基线。摘要仅能核对两个时点，不证明窗口内从未出现瞬态故障。
* 入口日志只看 server 的完成事件。按实际经过时间向上取整并显式传 `--tail=-1`，避开 [kubectl 按选择器取日志默认每 Pod 十行](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_logs/)。失败、空页或无法验证的完成耗时标为 `unknown`。日志窗口可能有并发流量、滚动和轮转，仅作辅助观察，无法逐次绑定探测。
* 正常退出为 0。读写、身份、恢复或基线失败为 1。参数格式错误可返回 2。运行结束但至少一个服务没有有效样本为 3。中断会尝试恢复已确认的变更，不能把退出码当作部署已恢复的唯一证据。

暴露问题的旧对照用模拟 CPU 25m、等待 1 秒、每次请求 3 秒且间隔 2 秒。8 次请求连同等待共 41 秒，原日志查询只回看 31 秒。新测试核实回看 41 秒。写入被拒或 rollout 超时都不进入 8 次正式测量，中断时没有向尚未测试的第二个服务发命令。

## 恢复遇到控制器更新

恢复开始前若发现同一部署已回到原始 spec，直接核实 rollout，不发送重复补丁。若恢复请求失败但读回的版本已变化，仅当 UID 与本次已确认的完整 spec 仍相符时，才用新版本再尝试一次。若读回的是原始 spec，仍须确认发布完成。再次冲突、UID 改变或配置有其他变化，停止并报告未确认恢复。普通设值失败不会套用这个恢复重试规则。

`Run-Laptop.ps1 -Action sweep` 通过 `scripts/laptop_entry.sh` 调用同一个脚本。旧镜像需要先更新，不能从本地测试推断笔记本或线上已生效。

## 遇到不能完成的档位

若 kubectl 等待发布超时或报告已超过发布期限，且控制器确实已观察当前代次、至少有一个更新的副本、仍有副本不可用，记为 `excluded incomplete rollout`。先恢复原始 CPU 并重新核实 rollout、UID 和配置，再测下一档。此时无法判断是哪个副本不可用，也不推断原因。[kubectl 的发布判断](https://github.com/kubernetes/kubectl/blob/v0.36.1/pkg/polymorphichelpers/rollout_status.go#L68-L83)还区分未更新和老副本未退出，这些状态本身不能说明服务被 CPU 拖慢。

离线对照依次尝试 5m 和 25m。第一档发布未完成时执行 0 次正式探测，回到现场 300m/50m 后再切换到第二档，记录 8 次，最后再次恢复。若是客户端进程超时、权限错误、未知报错格式、控制器观察滞后、无法核实状态或恢复失败，整次运行仍会停止。
