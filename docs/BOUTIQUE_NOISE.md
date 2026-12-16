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

## 随机抽样与中断恢复

[批量入口](../scripts/holmes_batch.py)按题号和重复序号确定随机种子。lab 保留原有三项的目录顺序。新商城调查只从上表前两种独立工作负载中抽取，选一项或两项。混合批次按题目所属应用分别取样。指定列表沿用输入顺序，拒绝未知、空白、重复和与应用不兼容的项。单题 pilot 接受同样的列表、`none` 或 `random`，单题随机取第一次重复。批次传给 pilot 的是已选定的列表。

- 新批次只在启用了额外干扰且含商城题时写入 `boutique_noise_version=owned-v1`。计划及所有分片的每行都记录该版本，行内保留实际选择的 `noise`。续跑前核对已写入和待发布的结果，发现不一致会停止。
- 旧批次沿用当时的三项候选规则。已经成功的调查直接核验原始凭据并跳过，不重新给它分派干扰。尚未执行或需要重试的商城题若会抽到 lab 专用项，停止整个计划的新派单。原参数恢复时仍会发布当前分片已核验的暂存答案，不提高启动上限、不扩大重复目标。保留原件，用新 tag 启动新的实验。不得删除版本字段来切换抽样方法。
- 离线检验使用合成题号 S1 到 S32，各重复一到三次，按目录原顺序调用 `pick_noise("random", sid, rep)` 和带 `boutique=True` 的版本。旧规则有 72/96 个组合包含 lab 专用项，新规则为 0/96。其余 24 个组合两边相同。这个固定样本只衡量抽样兼容性，未启动任何集群或模型。详见[抽样测试](../tests/test_boutique_noise_selection.py)和[中断恢复测试](../tests/test_boutique_noise_recovery.py)。
