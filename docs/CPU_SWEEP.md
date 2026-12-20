# CPU 故障题的本地定标

原始目标是选出能使 Boutique 变慢、同时 Pod 仍可用且业务容器不重启的 CPU 上限。脚本需要管理权限。以下验证全部用模拟资源，没有向真实集群发命令，也没有据此更新历史题目或成绩。

## 为什么要核对容器和写入

对 [旧脚本](https://github.com/AyinLee987/k8s-sop-triage/blob/6c7a3cbe/scripts/sweep_cpu_limit.py) 的内存假对象对照中，设值被拒但上一次 rollout 成功，依旧会做 8 次测量并返回成功。辅助容器显示就绪、重启 0 次时，业务容器可以同时未就绪、已重启 3 次。两个服务的首个测量被打断后，旧清理逻辑还会写入没测过的第二个服务。这里没有证据证明历史定标确实发生了这些情况。

[kubectl 的默认容器选择器](https://github.com/kubernetes/kubectl/blob/v0.36.1/pkg/cmd/set/set_resources.go#L86-L97)是通配符，[普通与初始化容器都会参与](https://github.com/kubernetes/kubectl/blob/v0.36.1/pkg/cmd/set/set_resources.go#L207-L209)。[rollout status](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_rollout/kubectl_rollout_status/) 默认还可能改为跟随新版本，单靠它无法证明这次设值成功。

## 条件写入和恢复

[校准模块](../triage/cpu_sweep.py)从当前 Deployment 读取实际 CPU limit 和 request。只接受仓库中固定的 Boutique 业务部署，按清单约定选择 server、redis 或 main。必须同时具备两个 CPU 值。状态变更通过 [JSON Patch 的测试条件](https://kubernetes.io/docs/reference/using-api/api-concepts/#updates-to-existing-resources)校验 UID、最新资源版本、代次、目标容器名和两项旧值，只替换指定容器的两项 CPU。

[更新部署注解也能推动代次前进](https://github.com/kubernetes/kubernetes/blob/v1.33.0/pkg/registry/apps/deployment/strategy.go#L110-L115)。等待后重新检查 UID 和完整 spec，允许这些元数据变化。只有仍与本次已确认变更相符时才恢复现场原值。无法确认写入、对象被替换、配置发生外部变化或恢复失败时，停止后续操作并报告原来两项 CPU。**看到 restore unconfirmed 时，请核实实际配置和滚动状态再重试。** 进程被强制结束、连接故障、并发修改均可能需要人工恢复。

在仓库根目录用 `python -B -I -S -X utf8 tests/cpu_sweep_wire.py --kubectl "$KUBECTL"` 复核。指定本机二进制绝对路径，使用临时配置、模拟 API 和假 rollout 等待。在副容器排在前面且含初始化容器的合成 Deployment 上，300m/50m → 25m/25m → 300m/50m，两次写入只作用于 server。资源版本 101 → 103 → 105，再次发送过期补丁被拒绝。该验证检查真实客户端发送的内容，API 的更新语义由测试替身模拟。
