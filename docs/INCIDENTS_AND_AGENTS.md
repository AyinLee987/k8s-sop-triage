# 告警归并和多 Agent 冲突：调研（2026-12-10）

用户在第 0 步（`docs/ALERTING.md` 第 9 节）之后提的两个问题：

1. 一个故障多次报警，是不是应该先判断属不属于同一个故障，再开始排障？
2. 以后如果给 Agent 改集群的权限，多个故障同时出现、派出多个 Agent 时，怎么保证它们不打架？

只是调研，还没有改代码。Agent 只读的规矩不变。

## 1. 一个故障多次报警

**结论：要先归并。** 业界的做法几乎都是先把告警归并成一个"事故"（incident），一个事故只开一次排查。
归并分几层，越靠前越便宜、越粗。

| 层 | 做什么 | 我们现在 |
| --- | --- | --- |
| 告警规则 | `for`：条件要持续多久才响。`keep_firing_for`：条件消失后再保持多久才算恢复，专门治"消了又响" | 有 `for`，没有 `keep_firing_for`。Prometheus 支持它；Loki 文档没提，规则引擎是从 Prometheus 来的，需要在集群上试 |
| Alertmanager | `group_by` + `group_wait`：等 30 秒，把同一批告警收齐一起发。`inhibit`：上游告警在响时压住下游症状告警 | 按 namespace 分组、group_wait 30 秒；没有自己写的抑制规则 |
| 事故（接收程序这层） | 新告警挂到"还开着"的事故上，不另开。事故有自己的生命周期：只要还有告警在响就开着，全部恢复后再等一段才关 | 简化版：正在排查、或者排查结束后 10 分钟内来的告警算同一次。按排查时间算，不看事故是否还开着 |
| 语义、拓扑 | 按服务依赖关系、历史上一起出现的规律、文字相似度判断；拿不准的交给大模型判断 | 没有 |

各家怎么做：

- **PagerDuty** 有三种归并方式：按时间窗口、按字段内容、用机器学习按标题相似度和历史上一起出现的频率。三种都是把新告警挂到"还开着的事故"上。
- **incident.io**：每条告警路由配一个归并窗口，开启时默认 30 分钟，最长 48 小时。告警来了先找有没有相似告警的活跃事故。
- **Datadog Bits AI SRE**：同一个服务、同一时间段响的几条告警并成一次调查。也会按标签、标题和事故时间线的语义相似度，把告警关联到已有事故上。
- **研究和大厂系统**：
  - 微软 DiLink 用 610 个服务的依赖图做事故关联。论文把"同一个故障引起的事故聚成一组"（aggregation）和"判断两个事故是否相关、重复、互为原因"（linking）分成两个问题。
  - COLA（ICSE 2024，已在一家大型云上线）先用时间和拓扑上的相关性给告警两两打分，只把拿不准的交给大模型，大模型参考告警的 SOP 来判断，F1 0.90–0.93。
  - iPACK、GRLIA 是同类工作。

对我们的意义：

- **FL01 那次为什么开了两次排查**：告警 12:18:48 消了，12:23:18 又响，中间只隔 4.5 分钟。但第一次排查 12:10:56 就结束了，到又响时已经过了 10 分钟冷却。按业界的"事故开着就挂上去"，事故从第一条告警开始，告警全部恢复后再安静 N 分钟才关。N 取 15 分钟的话，这次会并进同一个事故。
- **代价**：窗口越长，越可能把紧接着发生的另一个真故障也并进来。Prometheus 用户讨论 `keep_firing_for` 时也提到"后续告警被吞"。缓解办法：挂进来的告警如果和已有结论对不上（比如结论是 CPU，新来的是大量 500），不另开排查，但交给 Agent 做一次追加检查，或者通知人。这就是 COLA 的分工：规则先粗分，拿不准的再让模型判断。
- **"先判断再排障"不能等太久**：group_wait 30 秒就是"收齐"和"及时"之间的取舍。入口只适合做秒级的规则归并；"是不是同一个根因"这种细判断，交给排查本身和事后关联。

## 2. 多个 Agent 有写权限时怎么不打架

现状：Agent 只读，接收程序同一时间只跑一个排查，所以现在不会打架。

**打架有四种：**

| 类型 | 例子 |
| --- | --- |
| 两个 Agent 改同一个对象 | A 把 CPU 上限调高，B 同时回滚这个 Deployment，最后生效的是后写的那个，另一个的修复悄悄没了 |
| 改的对象不同，但互相影响 | A 为了修 X 重启 Pod，把 B 正在看的日志和现场清掉了；A 扩容了 B 正在压测或限流的服务 |
| 把别人的修复当成故障 | B 排查时看到"刚刚有人改了 Deployment"，在 v4 的题里"最近的变更"正是重要线索，于是把 A 的修复当成可疑变更回滚 |
| 和集群里其他自动化打架 | Argo CD 开了 self-heal 时，几分钟内就会把直接用 kubectl 改的东西改回去；HPA 和手动扩缩容互相覆盖 |

**业界和研究的做法（从源头到兜底）：**

1. **先减少并行**：做好第 1 节的归并，同一个故障只派一个 Agent 负责，类似事故指挥官制度：一个事故一个负责人。
2. **读写分离、只有一个执行者**：排查的 Agent 只读、只提方案，真正动集群的只有一个执行者，按顺序执行。
   - **STRATUS**（NeurIPS 2025，IBM 和 UIUC）就是这样。它有检测、诊断、缓解、撤销四个 Agent，只有缓解和撤销能写。规则是"同一时间最多一个写的 Agent"，写操作严格串行，每套系统（每个 namespace）只跑一份。论文明说多个写 Agent 同时工作不在它的范围内，只提了一个没实现的扩展：协调器只在"这次要改的资源和已被锁住的资源不重叠"时才放行。
   - **Facebook 的自动修复系统 FBAR**：先查黑名单，再看速率限制和容量预检查，不通过就停下交给人。
3. **按对象加锁（租约）**：动手前给要改的对象（比如 `boutique/Deployment/frontend`）拿一把锁，锁上写着事故编号和过期时间，拿不到就等或者交给人。
   - Kubernetes 自带的 Lease 对象就能做这件事。
   - StackStorm 的 `concurrency.attr` 策略是同一个思路：同一个参数值（比如同一台主机）同一时间只跑一个动作，多出来的排队或取消。
4. **乐观并发和字段归属**：
   - Kubernetes 每个对象都有 resourceVersion。带着它去更新，中间别人改过就会失败（409），不会悄悄覆盖。
   - server-side apply 可以给每个 Agent 一个自己的 field manager，改到别人负责的字段时会报冲突，前提是不加 `--force-conflicts`。
   - ICML 2026 一篇立场论文认为，多 Agent 的很多失败其实就是并发问题（读到旧数据、更新丢失、结果不一致）。大模型想得久，我们一次排查 8 分钟，诊断时看到的状态到动手时可能已经变了。所以动手前要重新确认"我诊断时看到的状态还在"。
5. **变更可见**：每个 Agent 的每次修改都打标记（谁、哪个事故、为什么），写进统一的变更记录。别的 Agent 排查时先读这份记录，把这些修改当成已知变更，而不是嫌疑。
6. **通过 Git 改（GitOps）**：生产上多数集群用 Argo CD 或 Flux 管，直接 kubectl 改会被改回去。Agent 提交 PR，合并本身是串行的，自带冲突检测，可以审查，也可以回滚。
7. **限制影响范围，必须能撤销**：
   - 每个动作都必须有撤销办法，没有就不允许做。STRATUS 把删除文件换成移到备份目录。
   - 改完立刻验证。STRATUS 用告警数、违反 SLA 的数量、不健康节点数算一个严重程度，变差了就撤销回改之前的状态。
   - 限制同时进行的修改数量，能 dry-run 的先 dry-run，留一个一键停止的开关。
   - Google SRE 的说法是：底层工具本身必须做不到单独把生产搞挂，不管调用它的是人还是程序。
8. **分级授权**：验证过的固定操作可以自动做，中等风险要人批准，新情况由人主导、Agent 辅助。

**对我们的建议**（真要给写权限时，分阶段，每一步都由用户定）：

| 阶段 | 做法 |
| --- | --- |
| 1 | Agent 只提修复方案，人批准后由脚本执行（`fix_records.py` 已经能按步骤执行正确修复） |
| 2 | 只有一个执行者；按工作负载加锁；每次修改打标记、记进变更记录；改完验证，变差就撤销；同一集群同一时间只执行一个修改 |
| 3 | 第 1 节的归并做好、锁和变更记录到位以后，才考虑多个 Agent 并行 |

## 资料

- PagerDuty：[Intelligent Alert Grouping](https://support.pagerduty.com/docs/intelligent-alert-grouping)、[Time-Based Alert Grouping](https://support.pagerduty.com/docs/time-based-alert-grouping)、[Content-Based Alert Grouping](https://support.pagerduty.com/docs/content-based-alert-grouping)
- incident.io：[Grouping alerts](https://docs.incident.io/alerts/grouping-alerts)、[Alert grouping](https://docs.incident.io/alerts/alert-grouping)
- Datadog：[Bits AI SRE](https://www.datadoghq.com/product/bits-ai-sre)、[Bits AI for incident management](https://datadoghq.com/blog/bits-ai-for-incident-management)
- Prometheus `keep_firing_for` 的取舍：[prometheus-users 讨论](https://groups.google.com/g/prometheus-users/c/Ihh1Dk0puQw)、[prometheus#14084](https://github.com/prometheus/prometheus/issues/14084)；Loki 规则格式：[Loki alerting](https://grafana.com/docs/loki/latest/alert/)
- 微软 DiLink：[Dependency Aware Incident Linking in Large Cloud Systems](https://ar5iv.labs.arxiv.org/html/2403.18639)；iPACK：[arXiv 2302.09520](https://arxiv.org/pdf/2302.09520)；GRLIA：[arXiv 2108.12179](https://arxiv.org/pdf/2108.12179)
- COLA：[Knowledge-aware Alert Aggregation in Large-scale Cloud Systems](https://arxiv.org/abs/2403.06485)
- STRATUS：[arXiv 2506.02009](https://arxiv.org/abs/2506.02009)（全文 [HTML](https://arxiv.org/html/2506.02009v2)）
- 并发：[Position: Multi-Agent Systems Should Prioritize Concurrency Control（ICML 2026）](https://proceedings.mlr.press/v306/yang26dy.html)；[Why Do Multi-Agent LLM Systems Fail?（MAST）](https://arxiv.org/abs/2503.13657)
- Kubernetes：[Server-Side Apply](https://kubernetes.io/docs/reference/using-api/server-side-apply/)
- FBAR：[Making Facebook self-healing](https://engineering.fb.com/2016/07/11/production-engineering/making-facebook-self-healing-automating-proactive-rack-maintenance/)
- StackStorm：[Policies（concurrency.attr）](https://docs.stackstorm.com/reference/policies.html)
- Argo CD self-heal 和手工修改的冲突：[How to Handle kubectl edit vs GitOps Conflicts](https://oneuptime.com/blog/post/2026-02-26-how-to-handle-kubectl-edit-vs-gitops-conflicts/view)
- Google SRE：[The Evolution of Automation at Google](https://sre.google/sre-book/automation-at-google/)、[AI in SRE](https://sre.google/resources/practices-and-processes/ai-engineering-reliable-operations/)
- 分级授权：[Agentic incident response tiers](https://dzone.com/articles/agentic-incident-response-tiers)（业内文章，不是厂商文档）
