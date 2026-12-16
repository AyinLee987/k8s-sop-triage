# Boutique 可选干扰的创建与回收

额外干扰默认关闭。第四版的常驻背景服务、业务 Pod 的日志边车与这里的临时工作负载分别管理。只有专用且单人控制的实验环境才适合这一流程。已有的 [lab 干扰验证](../scripts/validate_noise.py)不能替代 Boutique 在实际环境中的验证。

## 发生过什么

在[模拟集群](../tests/test_boutique_noise.py)同时请求 `failing_job` 和 `old_oomkill`。原流程先后调用四次应用操作，共享配置重复应用了两次。第一次等待抛错时只完成前两次应用。两条路径均调用了重置，但 Boutique 重置跳过了所有干扰清理，只要模拟的应用检查健康就能记录重置成功。真实集群上尚未测量发生率。原 24 份 FL 学习调查均未选择这些干扰，不据此修改历史分数。

| 选项 | 临时对象 | 使用条件 |
| --- | --- | --- |
| `failing_job` | Job/stats-report | 有意等待报表任务失败 |
| `old_oomkill` | Deployment/log-shipper | 等待独立采集器重启并就绪 |
| `unrelated_rollout` | lab 的 api 和 worker | 不适用于 Boutique，拒绝注入 |

前两项共用一个 ConfigMap/ops-scripts。工作负载使用 lab 的本地镜像，镜像拉取策略为 Never。只装了商城的机器不一定有这个镜像。等待或健康检查失败要作为环境问题处理。

## 一次调查如何结束

1. [生命周期](../triage/lifecycle.py)在刷新应用前核对模板与预期对象，并用 [kubectl get](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_get/) 查询是否已有同名资源。读失败或存在冲突则停止。此时 pilot 的异常复位不会写入命名空间。
2. [临时对象登记](../triage/boutique_noise.py)通过 [kubectl create](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_create/) 创建，只记下本次成功返回的 UID。共享配置只创建一次。等待失败或只完成部分创建时，仍按已经尝试的对象逐一核实。
3. 复位先核对 UID，按相反顺序处理工作负载，最后处理共享配置。被替换、归属不明或无法确认已清除的对象会保留并报错。若工作负载仍可能存在，共享配置也保留。即使某项清理失败，也会继续处理其他工作负载，尝试原故障复位及健康验证。
4. 清理未完成会导致调查失败。先核实环境再选择是否[重试](BATCH_RECOVERY.md)。已产生的模型用量仍需计入启动成本。

**并发边界**　核对 UID 和按名删除是两个请求。[kubectl delete 的说明](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_delete/)指出它不检查资源版本。无法保护两个请求之间恰好发生的并发替换。登记在进程内，突然终止后不会自动获得删除同名资源的权限。下次预检遇到遗留对象会停止。以上保护只覆盖本节列出的临时干扰，原有整个试验命名空间的刷新和场景复位仍要求独占环境。
