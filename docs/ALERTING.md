# 告警接入（2026-12-08 起）

目标：用 Alertmanager 当事件管道，一端接实验集群，另一端接排障 Agent（HolmesGPT + v4 提示词 + SOP），
做到故障自动发现、自动触发排障。用户定的做法：

- C 方案：装 kube-prometheus-stack；哪个集群做实验就装到哪个集群（tiktok-k8s-lab、sop-lab-2、sop-lab-3）。
- 用开源方案：自己部署 Holmes 的 HTTP 服务 + 自己写一个接收告警的小程序，不用 Robusta SaaS
  （Robusta 的告警自动排障只在 SaaS 和商业自托管版里有，开源版不调 Holmes）。
- 排障结论先存本地文件。
- 自动触发的模型花费不用事先报价。
- 装 Loki（更贴近生产）；允许 Prometheus 读全集群、读控制面组件的指标。
- **一切决定以贴近实际生产为主**（2026-12-09）。为了实验干净要偏离生产时，先说明偏离点和理由，由用户定。

目前做完的：监控栈装在 sop-lab-3 上，用 FL04 验证过告警能按时响、能自动消失；
给 boutique 加了 eBPF 请求指标（OBI，关 Go 专用钩子）；Holmes HTTP 服务和接收告警的程序已经接通，
FL04 端到端跑通过一次（第 8 节）。还没做：另外两个集群。

## 1. 装了什么

全部在 `monitoring` 命名空间，helm 用固定版本的容器镜像 `alpine/helm:3.19.0` 在 kind 网络里跑，本机不装东西。

| 组件 | chart 和版本 | 作用 | 配置文件 |
| --- | --- | --- | --- |
| kube-prometheus-stack | prometheus-community/kube-prometheus-stack 93.10.0 | Prometheus、Alertmanager、Grafana、kube-state-metrics、node-exporter、默认告警规则 | `monitoring/kps-values.yaml` |
| Loki | grafana/loki 7.7.0 | 存全部 pod 日志和 k8s 事件（单副本，文件存储，保留 48 小时），跑 LogQL 告警规则 | `monitoring/loki-values.yaml` |
| Alloy | grafana/alloy 1.16.0 | 每个节点收 pod 日志和 k8s 事件，送进 Loki | `monitoring/alloy-values.yaml` |
| OBI | open-telemetry/opentelemetry-ebpf-instrumentation 0.16.7（程序 v1.0.0） | 从内核里量 boutique 每个服务的请求数、耗时、状态码（第 5 节） | `monitoring/obi-values.yaml` |
| boutique 告警规则 | — | 三条用户侧告警（第 3 节） | `monitoring/loki-rules-boutique.yaml` |

安装：`.\scripts\Install-Monitoring.ps1 -Cluster sop-lab-3`（可重复跑；拒绝 sg-prod-01）。
Grafana 用户 admin，密码在 `.local\monitoring\<集群>\grafana-admin-password`（不提交）。

Prometheus 每 15 秒抓一次、保留 2 天或 2GB；Alertmanager 路由暂时是 chart 默认（全部发到 null），
接收程序做好后再改成把 Boutique 告警发给它。

## 2. 控制面改动和还原

kubeadm 把 controller-manager、scheduler、etcd 指标、kube-proxy 指标都绑在 127.0.0.1 上，Prometheus 在 pod 里够不着。
安装脚本（不加 `-SkipControlPlane` 时）改成 0.0.0.0：

- 节点上 `/etc/kubernetes/manifests/` 里的 kube-controller-manager、kube-scheduler（`--bind-address`）、
  etcd（`--listen-metrics-urls`）。原文件备份在节点的 `/etc/kubernetes/manifests-backup/`。
- `kube-system/kube-proxy` ConfigMap 的 `metricsBindAddress` 改成 `0.0.0.0:10249`，原配置存在
  `.local\monitoring\<集群>\kube-proxy-config.conf.orig`，然后重启 kube-proxy。

还原：把备份的三个文件拷回 `/etc/kubernetes/manifests/`（kubelet 会自己重建这几个 pod），
把 kube-proxy ConfigMap 的那一行改回原值并 `rollout restart daemonset/kube-proxy`。

装完 sop-lab-3 上 13 个抓取目标全部 up（apiserver、coredns、controller-manager、etcd、kube-proxy、scheduler、
kubelet、kube-state-metrics、node-exporter、Prometheus、Alertmanager、Grafana、operator）。

## 3. boutique 的三条告警

[仓库里的三条规则](../monitoring/loki-rules-boutique.yaml) 读取前端的 `request complete` 日志，排除 v4 的两个固定会话和带 `b05e0001-` 前缀的探针会话。采集时丢失会话字段就无法排除这部分流量。规则还按精确路径或固定会话排除 [Kubernetes 健康检查](HEALTH_SCOPE.md)，每 30 秒计算一次。

| 告警 | 条件 | 持续 |
| --- | --- | --- |
| BoutiqueSlowRequests | 最近 2 分钟有效请求中，耗时 ≥180 ms 的比例 >5% | 1 分钟 |
| BoutiqueServerErrors | 最近 5 分钟估计的 5xx 错误记录数 >2 | 1 分钟 |
| BoutiqueCheckoutSlow | 最近 5 分钟下单请求的有效耗时中位数 >200 ms | 2 分钟 |

**拒卡只从下单 500 中扣减。** 只有路径为 `/cart/checkout`、消息为 `request error`、错误字段指明拒收卡种的日志才参与扣减。下单 500 条数减去拒卡条数，最低记为零，再加上其余 5xx。这样拒卡不会掩盖其他路径的 500 或下单 502。规则按行估算，重复或跨请求的拒卡仍可能漏算下单 500，重复完成行也可能放大错误数。按请求 ID 分组在本机 Loki 实测遇到 501 个不同错误 ID 就超出默认查询上限，详见[合成对照](LOGQL_CHECKS.md)。

延迟计算只使用路径、状态和耗时有效的完成行，慢请求比例的分子与分母使用相同过滤条件。损坏的日志不会直接使整窗查询失败。状态有效的 5xx 即使耗时损坏也仍计入错误数。缺数据、下单只返回 422 等情况都可能没有告警，[恢复验收](OBSERVATION.md) 还要核对请求 ID、样本量、成功下单和其他失败等证据。

[逐副本核对慢行数、总量和比例](LOGQL_CHECKS.md#按副本查看慢请求)。用 `python -m monitoring.logql.pod_slow --query ratio` 打印临时诊断查询，另查 `total` 与 `unassigned_total` 核实分母和未分配流。保留全站告警。

触发排障只用这三条用户侧告警。默认规则里的 CPUThrottlingHigh、KubePodNotReady 等只当背景。排障时前端观测只回看 150 秒，比两条五分钟规则的窗口短。收到告警时短窗口正常，也无法据此判断此前五分钟内没有异常。接收端的调用上限、重启和恢复见[接收器可靠性](RECEIVER_RELIABILITY.md)。

## 4. FL04 验证（不调模型）

`.\scripts\Run-Laptop.ps1 -Action validate -Scenario FL04 -Observe 900 -Cluster sop-lab-3`，
同时每 15 秒记录告警状态。下表是第一次（装 OBI 前）；装 OBI 后又跑了一次（14:18–14:38，`results/validation/FL04@sop-lab-3.json` 是这一次），告警同样在还原后消失，用户侧数字见第 5 节。

| 时间（UTC） | 事件 |
| --- | --- |
| 11:21:26 | BoutiqueSlowRequests 进入 pending（注入开始后约 1.5 分钟） |
| 11:22:26 | BoutiqueSlowRequests 响（productcatalogservice 网络延迟生效后约 45 秒） |
| 11:26:59 | BoutiqueCheckoutSlow 响 |
| ~11:37 | 脚本还原故障 |
| 11:39:23 | 两条 Boutique 告警都消失（还原后约 2 分钟） |

故障期间 80.8% 的请求超过 180ms，中位数 1454ms。BoutiqueServerErrors 没响（本来就不该响）。
滚动更新时短暂的 KubePodNotReady 都没到响的程度。

默认规则的问题：

- CPUThrottlingHigh 在 cartservice 的诱饵 sidecar 上响了（84%），还原后自己消失；真正的原因 frontend 只被限流 12%，
  低于 25% 的阈值，没响。
- **promo-feed-sync（v4 题库特意放的后台任务，设计成一直被限流，89%）的 CPUThrottlingHigh 健康时也一直响**
  （第二次 FL04 还原后同样）。
  不影响触发（只用 Boutique 告警触发），但以后把告警列表交给 Agent 当背景时它会一直在里面。待办：静默它或从规则里排除。

## 5. eBPF 请求指标（OBI）

OBI（OpenTelemetry eBPF Instrumentation，原 Grafana Beyla）在每个节点跑一个 pod，在内核里挂钩子，
看到请求进出就算耗时，再解析 HTTP / gRPC 头拿到接口名和状态码。boutique 一行不改。

设置（`monitoring/obi-values.yaml`）：

- 只看 boutique 命名空间。
- 只观察：关掉"往流量里写追踪头"（context propagation）和网络流量采集，所以不要 host network、不要 NET_ADMIN。
- 不用特权模式，只给应用指标需要的能力（BPF、PERFMON、SYS_PTRACE、NET_RAW、CHECKPOINT_RESTORE、DAC_READ_SEARCH）+ hostPID。
  账号只能读 pods、services、nodes、replicasets（给指标打 k8s 标签）。
- 前端路由归并成 `/product/{id}` 等，忽略 `/_healthz` 和 `/static/*`。
- 关掉 Go 专用钩子（`OTEL_EBPF_SKIP_GO_SPECIFIC_TRACERS=true`，2026-12-09 用户定）：Go 服务多出的 CPU 减半，
  代价是发给两个 Node.js 服务的调用认不出方法名（见下面的对照）。
- 指标从 pod 的 9090 端口给 Prometheus 抓（ServiceMonitor），不往外发 OTLP。

能拿到的指标（都带 deployment、pod、方法名、状态码）：

| 指标 | 内容 |
| --- | --- |
| `http_server_request_duration_seconds` | frontend 每个路由的耗时和状态码 |
| `rpc_server_call_duration_seconds` | 每个后端服务每个 gRPC 方法自己算的耗时 |
| `rpc_client_call_duration_seconds` | 调用方看到的耗时 |
| `db_client_operation_duration_seconds` | cartservice 访问 redis（HMGET、HMSET…） |
| `http_client_request_duration_seconds` | loadgenerator 和 v4 背景负载发出的请求 |

### 离线核对商品目录与推荐调用

遇到商品页慢、推荐服务也慢，先查推荐服务发出的 ListProducts，再分别看前端和结账服务的 GetProduct。时间相近的调用可能属于不同请求。[两端中位数](RPC_MEDIANS.md)只能帮助选择下一条要查的路径。

```powershell
python -B -X utf8 -I -S scripts/obi_rpc_review.py --query
# 示例假定原查询指定 time=1800000000，文件仅保存在本地
python -B -X utf8 -I -S scripts/obi_rpc_review.py --at 1800000000 --file C:\temp\rpc.json
```

第一条打印固定表达式。有监控读取权限的值班人员可用 [Prometheus 瞬时查询](https://prometheus.io/docs/prometheus/latest/querying/api/#instant-queries) `/api/v1/query`，传入该表达式和明确的 Unix 秒数 `time`，保留原始 JSON。选本次事件内的两分钟，避开上轮演练。第二条读取原始矩阵，可用 `--stdin` 代替文件，加 `--json` 输出结构化结果。勿使用按步长重采样的 `query_range`。工具不联网，也无法从响应认证查询者、时间参数或来源。原始标签可能敏感，勿提交导出文件。

- 使用 [OBI 1.0 的 RPC 标签](https://github.com/open-telemetry/opentelemetry-ebpf-instrumentation/blob/v1.0.0/pkg/export/attributes/attr_defs.go#L421-L442)，必须能识别 boutique 的业务 deployment 与 pod。按观测端和完整标签分组，保留副本、采集器、方法和状态的区别。编号指向原响应的第几条序列。未解析的方法和状态单列，不并入已知方法或成功调用。
- 每行只算首末采样之间的增量，保留相对时间。不用会在窗口两端外推的 [increase](https://prometheus.io/docs/prometheus/latest/querying/functions/#increase)。[ServiceMonitor 默认每 15 秒抓取](https://github.com/open-telemetry/opentelemetry-helm-charts/blob/opentelemetry-ebpf-instrumentation-0.16.7/charts/opentelemetry-ebpf-instrumentation/values.yaml)。相邻采样超过 22.5 秒、点位不齐、缺桶、可见重置或计数冲突时不给数量。两次采样间重启且计数已追平仍可能漏检。
- [前端告警](../monitoring/loki-rules-boutique.yaml#L21-L59)按 HTTP 请求耗时 ≥180 毫秒计算。这里仅在 RPC 上沿用这个时间阈值作参照。[默认桶](https://github.com/open-telemetry/opentelemetry-ebpf-instrumentation/blob/v1.0.0/pkg/export/bucket.go#L24)在 100 和 250 毫秒之间没有分界。用总增量分别减去 ≤250 和 ≤100 毫秒的增量，得到下限和上限。7 次全为 110 毫秒和 7 次全为 220 毫秒都会得到 0 至 7 次。不能换算成受影响用户数。
- 没有序列、没有新增调用、方法不明都不支持排除故障。不同采集点的时间和人群可能不同。要区分同一次请求中等待发生在哪里，需补[同一次调用的父子关联](RECOMMENDATION_DELAY.md#同一时间有两笔推荐时怎样关联)。[本地回环检查](PROMETHEUS_CHECKS.md#商品目录与推荐调用)只验证查询和计算。

### sop-lab-3 上的试验（2026-12-08）

| 检查 | 结果 |
| --- | --- |
| WSL2 + kind 能不能跑 | 能。内核 6.18 有 BTF；节点里有 tracefs、debugfs |
| 10 个服务都有数据 | 有，加上 cartservice 访问 redis |
| 两端耗时有多大差异 | FL04 时 GetProduct 的 frontend 调用端中位数为 199 ms，productcatalogservice 服务端为 2.5 ms。ListProducts 两端分别为 181 ms 和 2.5 ms。两端差异值得追查，未逐次配对，无法据此量出网络延迟，见[中位数对照](RPC_MEDIANS.md) |
| pod 重启后指标会不会丢（文档里的已知问题） | 这次没丢：清场删 pod、再滚动更新，两次重启后 10 个服务都接着有数据 |
| 方法名 | Go 服务全对。非 Go 服务在 OBI 启动前就建好的 gRPC 长连接上显示 `_OTHER`；pod 重启后大部分恢复，currencyservice、paymentservice 仍有一部分 `_OTHER`。从 frontend（Go）这一侧看，所有下游方法名都对 |
| 日志里的报错 | 非特权模式下进不了 pod 的网络命名空间（`join target netns: operation not permitted`），一次 uprobe 回退到 tracefs 失败。上面的数据都在，暂时不管 |

开销（同一集群、同样流量，每分钟约 161 个前端请求；装前取 13:45–14:15，装后取 FL04 还原后的 14:45–15:05）：

| 项目 | 装 OBI 前 | 装 OBI 后 |
| --- | --- | --- |
| 前端耗时 p50 / p90 / p99 | 7 / 11 / 30 ms | 9 / 14 / 65 ms |
| 下单 p50 | 12 ms | 29 ms |
| boutique 总 CPU | 50 m | 63 m（+26%） |
| frontend CPU | 14.4 m | 20 m（+39%） |
| productcatalogservice CPU | 6.8 m | 10 m（+47%） |
| 非 Go 服务 CPU（cart、currency、recommendation） | — | 各 +13～15% |
| frontend 被限流的时间（健康，上限 200m） | 0.5% | 2.9% |
| FL04 故障时 frontend 被限流的时间 | 11.7% | 22.8% |
| FL04 故障时前端 p50 / 慢请求占比 | 1454 ms / 80.8% | 1482 ms / 80.9% |
| OBI 自己 | — | 16 m CPU，449 MiB 内存 |
| Prometheus 内存 | 231 MiB | 390 MiB（OBI 多了约 1900 条序列） |

绝对值很小，但对这个小应用来说相对开销不低，Go 服务（frontend、productcatalogservice）最明显，
大概是 Go 专用的 uprobe 钩子挂得多。**CPU 类故障会被放大**（FL04 里 frontend 被限流的时间翻倍），
所以装着 OBI 跑实验，题目难度和基线都会变。监控栈总内存从约 1074 MiB 涨到 1664 MiB。

为什么大：钩子在业务线程里同步执行，CPU 算在业务容器头上（也占它的 CPU 上限）；每次网络调用都要付一次。
按健康时 14:45–15:05 的调用量算，每次调用多花的 CPU：Go 服务约 0.2 ms（frontend 0.19、productcatalogservice 0.21），
Node / .NET / Python / Redis 约 0.06–0.13 ms。而 boutique 每次调用自己只干约 0.4 ms 的活
（productcatalogservice 6.8 m ÷ 16.3 次/秒），所以 0.2 ms 就是 +50%；每次请求要算几毫秒以上的真实服务，同样的钩子占比会小得多。
这个量级比 OBI 说的"极小开销"大，可能和 WSL2 虚拟机有关，未验证。adservice（Java）的 CPU 在不装 OBI 时也在 2.0～3.1 m 之间跳，算不出可靠的开销。

### 关掉 Go 专用钩子的对照（2026-12-08，健康状态，五个 20～30 分钟时段，流量都是每分钟约 161 个请求）

`OTEL_EBPF_SKIP_GO_SPECIFIC_TRACERS=true`：Go 服务不再挂 Go 库函数上的用户态钩子，改用和其他语言一样的内核层采集。
开钩子的时段之后、关钩子的时段之前都重启了 boutique 的 pod（连接都是 OBI 启动后建的）。最后卸掉 OBI 再测一次，核对基线。

| 项目 | 不装 OBI（13:45–14:15） | 开 Go 钩子（14:45–15:05） | 开 Go 钩子（15:15–15:35） | 关 Go 钩子（15:47–16:07） | 不装 OBI（16:13–16:33） |
| --- | --- | --- | --- | --- | --- |
| frontend CPU | 14.4 m | 20.4 m | 20.3 m | 17.4 m | 14.9 m |
| productcatalogservice CPU | 6.8 m | 10.2 m | 10.3 m | 8.7 m | 7.0 m |
| cart / currency / recommendation CPU | 5.2 / 6.2 / 5.3 m | 6.0 / 6.9 / 5.9 m | 5.9 / 6.9 / 5.9 m | 5.8 / 6.9 / 5.6 m | 5.4 / 6.2 / 5.3 m |
| 前端耗时 p50 / p90 / p99 | 7 / 11 / 29 ms | 9 / 14 / 65 ms | 9 / 14 / 68 ms | 9 / 13 / 54 ms | 7 / 11 / 31 ms |
| 下单 p50 | 12 ms | 29 ms | 29 ms | 14 ms | 12 ms |
| frontend 被限流的时间 | 0.5% | 3.0% | 2.9% | 1.4% | 0.5% |
| OBI 自己的 CPU | — | 16.4 m | 16.5 m | 12.4 m | — |
| gRPC 方法名认不出（`_OTHER`）的比例，frontend / checkoutservice 发出的调用（见下面"代价"） | — | 0% / 0% | — | 29% / 37% | — |

结论：

- 两次不装、两次开钩子的数字都几乎一样，时段之间的波动很小。
- 关掉 Go 钩子，Go 服务多出来的 CPU 少了约一半（frontend +6.0 → +3.0 m，productcatalogservice +3.4 → +1.9 m），
  每次调用约 0.1 ms，和其他语言一样。Go 贵一倍，确实是 Go 专用钩子造成的。
- 下单 p50 回到 14 ms，限流时间减半；p99 还是高（54 ms 对 30 ms）。
- 代价：Go 服务的 gRPC 方法名也要从网络数据里解析。认不出的调用全部是发给两个 Node.js 服务的
  （currencyservice、paymentservice，100% `_OTHER`），发给其他服务的 0%。29% / 37% 只是这两个服务占
  frontend / checkoutservice 调用量的比例。这两个服务的服务端本来就认不出（开钩子时 currencyservice 98%、
  paymentservice 33% `_OTHER`），开钩子时只能靠 Go 调用方这一侧补上。它们一共只有 3 个方法
  （Convert、GetSupportedCurrencies、Charge），丢了影响很小。调用方和服务端的耗时对比不受影响。
- 为什么认不出（看 OBI v1.0.0 源码 `bpf/generictracer/protocol_http2.h`、`pkg/internal/ebpf/bhpack/hpack.go`）：
  gRPC 请求头用 HPACK 压缩，接口名常常只发动态表里的编号。OBI 只要漏看这条连接上的任何一段请求头
  （每个头部帧只复制前 256 字节；一次收发里帧太多、内核程序扫不完；事件缓冲满；连接在 OBI 启动前就建好），
  就把这条连接的表标成"不可靠"，之后所有查动态表的字段都记 `_OTHER`，免得查错位记成别的值。
  标了之后，要等连接断开重连才会恢复，所以是整条连接 100% 丢。Node.js 这两个服务具体是哪种漏看没确认。
- 推测（没测）：关钩子后 OBI 一重启，Go 服务也会和其他语言一样，在 OBI 启动前建好的长连接上显示 `_OTHER`，
  直到 pod 重启。开钩子时 Go 服务不受这个影响。
- 剩下的开销（Go +21～28%，其他 +6～11%）就是"每次调用都要付钱、boutique 每次调用几乎不干活"。

试完先装回开 Go 钩子的配置；2026-12-09 用户定关钩子，`monitoring/obi-values.yaml` 已改，sop-lab-3 上是 release 第 2 版。

## 6. 对实验的影响

- 装了监控以后实验环境变了（多了 monitoring 命名空间、控制面绑定地址、OBI 的内核钩子），v4 之前的成绩不能直接和之后比；
  正式比较前要在装好监控的集群上重测基线。
- 实验脚本只管 boutique 命名空间，monitoring 不受清场、注入、还原影响。
- 现在 Agent 的账号和工具都没变，看不到 Prometheus 和 Loki。如果以后给 Agent 查（更像生产）：
  - 可以用两端耗时寻找值得追查的调用路径。对网络类题的实际帮助要单独测，需另找同次请求的网络证据。
  - Loki 保留 48 小时，Agent 能翻到上一轮实验的故障日志和事件（相当于 E-021 的泄漏），要把能查的时间限制在本轮注入之后。

## 7. 待办

1. ~~部署 Holmes HTTP 服务和接收程序~~：2026-12-09 做完，见第 8 节。
2. promo-feed-sync 的 CPUThrottlingHigh：静默或排除。
3. ~~OBI 开销~~：2026-12-09 用户定关 Go 钩子（第 5 节）。
4. 用 OBI 指标补充各服务的错误率和 p95 耗时。按同一方法、调用方、时间窗、状态和样本覆盖范围对照两端读数。若差异很大，提示补查同一次尝试的配对计时与[独立网络证据](RPC_MEDIANS.md)。
5. 装到 sop-lab-2 和 tiktok-k8s-lab（监控栈 + 告警排障）。
6. 装好监控后重测实验基线。
7. 决定 Prometheus / Loki / OBI 要不要给 Agent 查（见第 6 节）。
8. 查清 OBI 为什么认不出两个 Node.js 服务（currencyservice、paymentservice）的 gRPC 方法名：
   第 5 节列的四种漏看是哪一种（开 OBI 调试日志，或者在 pod 网卡上抓包看一次收发里有多少个 HTTP/2 帧、头部多大）。
   只影响方法名，不影响调用次数、耗时和"慢在哪一跳"，不急。
9. ~~告警响了是立刻查还是等几分钟~~：2026-12-09 用户定**立刻查**（更贴近生产）。告警触发的排障比实验早开始
   （FL04 那次注入开始约 5 分钟后告警响、5 分 17 秒开查，实验等 10 分钟），滚动更新留下的短暂报错还在，容易被当成原因
   （第 8 节 FL04 那次就把 cartservice 的滚动更新报成了次要原因）；这算告警触发方式本身的一部分，在第 9 节的评估里一起量。
10. 排障报告目前只写本地文件；以后可以再发到聊天群。
11. ~~告警归并改成"事故开着就挂上去"~~：2026-12-10 用户同意，接收程序已改（第 8 节"去重规则"）。
    [本地报告会提醒核对后并入的新告警类型](RECEIVER_RELIABILITY.md#排查期间并入的告警)。尚未自动追加调查，也未开放多 Agent 写权限。调研见 `docs/INCIDENTS_AND_AGENTS.md`。

## 8. 告警触发排障（2026-12-09 起）

```
Loki 规则（三条 Boutique 告警）→ Alertmanager → Service monitoring/alert-triage（ExternalName）
  → 接收程序 alert-triage-<集群>（Docker，kind 网络）→ Holmes HTTP 服务 alert-triage-holmes-<集群> 的 /api/chat
  → 只读账号查集群 → 报告写到 results/alert_triage/<集群>/
```

启停：`.\scripts\Start-AlertTriage.ps1 -Cluster sop-lab-3`、`.\scripts\Stop-AlertTriage.ps1 -Cluster sop-lab-3`。
启动脚本会签一个 72 小时的只读凭据（`-Hours` 可改），过期前或 Docker 重启后要再跑一次。

聊天接口只返回 `messages` 时，接收器会将它保存为 `conversation_history`。若两份历史都存在且内容冲突，事件会标记 `invalid_history`，保留已知用量，暂停发布诊断。详见[会话记录核对](HISTORY_CONSISTENCY.md)。

### 组成

| 部分 | 文件 | 说明 |
| --- | --- | --- |
| Alertmanager 路由 | `monitoring/kps-values.yaml` | `Boutique.+` 且 namespace=boutique 的告警发给 `http://alert-triage.monitoring.svc:8080/alertmanager`（带恢复通知），其他照旧发到 null |
| 服务名 | 启动脚本建的 `monitoring/alert-triage` | ExternalName，指向这个集群的接收程序容器名；集群里的 pod 能按名字访问 kind 网络上的容器（12-09 测过） |
| Holmes HTTP 服务 | `docker/holmes-server.Dockerfile`、`scripts/holmes_server.py` | 在实验镜像 k8s-sop-runner 上加 HolmesGPT 同一 commit（27c623e）的 `server.py` |
| 接收程序 | `scripts/alert_receiver.py`（测试 `tests/test_alert_receiver.py`） | 收告警、去重、量用户侧数字、拼提示词、调 Holmes、写报告 |
| 启停脚本 | `scripts/Start-AlertTriage.ps1`、`scripts/Stop-AlertTriage.ps1` | 签凭据、构建镜像、起两个容器、建服务名、从 Alertmanager 里试连一次 |

### Agent 和实验一致

和 v4 学习集基线（tag `v4-learn-S0`）用同一套：HolmesGPT 0.46.0（27c623e）、`holmes/config.yaml` 的 5 组工具
（kubernetes/core、kubernetes/logs、core_investigation、skills、boutique/metrics）、基础 SOP `holmes/skills/svc-sop-v0-metrics`
（12 个技能）、25 步、`.env` 里的模型（deepseek-flash）、v3 系统提示（关掉 HolmesGPT 自带的 general_instructions 和 style_guide，
换成 `holmes/prompts/system-v3.md`）、v4 的提问格式（生产环境说明 + 两步排查 + FORMAT_V4 的 JSON）。12-09 启动后逐项核对过。

和实验不一样的地方：

- 提问里"用户反馈：……"换成"告警系统报告：……"（告警名、开始时间、告警说明）。用户侧数字照旧，取开始排查前 150 秒的前端日志。
- 开始得早：告警响了就查，实验是故障开始 10 分钟后才问。
- HTTP 服务不给 Agent "问用户"的说明（命令行加了 `--no-interactive` 也会给），也不提醒它用 TodoWrite（v3 提示本来就关了）。差别很小。

### 去重规则

一次事故只查一次。每条告警按"指纹 + 开始时间"认。2026-12-10 起按"事故"记（用户定，调研见 `docs/INCIDENTS_AND_AGENTS.md` 第 1 节）：

- 第一条新告警开一个事故，同时开始排查。
- 事故开着的条件：它名下还有告警在响，或者最后一条告警恢复（以 Alertmanager 的 endsAt 为准）不到 15 分钟（`--quiet 900`），或者排查还在跑。
- 事故开着时来的新告警（包括同一条告警消了又响）都挂到这个事故上，不另开排查。事故关了以后再响才算新事故。
- 分组等待或投递延迟可能跨过 15 分钟边界。先处理同一通知里的恢复，再用新告警的 `startsAt` 和上次最后恢复的 `endsAt` 比较。新告警在第 899 秒复发，即使第 929 秒才送到，也并入上次事故。如果间隔已经达到 900 秒，且上次排查已结束、没有其他告警还在响，就另开一次。同组多条新告警有一条接得上就一起合并。每日额度仍按接收端实际开查的 UTC 日期计算。
- 只有新告警的开始时间位于最后恢复和收到通知之间，才据此改判。时间缺失、超前或倒序时沿用到达时的判断，同一通知里刚从在响变为恢复的事故按原规则合并。恢复时间缺失、晚于接收时间或早于可信的告警开始时间时，用接收时间代替。即使当天额度已满，也要记住旧告警已恢复，保留下一次尝试的机会。
- Alertmanager 每次通知都带着整组告警的当前状态，所以事故里某条告警不在通知的"正在响"里了，就当它已恢复（通知里有 endsAt 就用它，没有就按收到通知的时间算）。
- 只有旧事故告警的迟到通知无法说明当前告警已经恢复。接收端按指纹和开始时间核对事故归属，仍记下旧告警首次到达的恢复消息。混合通知中的当前告警、新告警照常处理。重启时能识别旧版日志中带键的过期恢复记录，旧版没有保存来信身份的跳过记录无法据此纠正。
- 每天最多查 30 次（防止告警来回跳）。接收程序重启后从 `events.jsonl` 恢复这些状态（看过的告警、开着的事故和其中哪些告警在响、当天次数）。
- 以前的规则是"排查结束后冷却 10 分钟"：FL01 的告警消了 4.5 分钟又响时冷却已过，开了第二次排查（第 9 节）。新规则下会并进同一个事故。

### 和实验互斥

两个容器带 `k8s-sop.cluster=<集群>` 标签，镜像是 k8s-sop-runner 派生的，所以：

- 告警排障开着时，`Run-Laptop.ps1` 会拒绝在这个集群上跑实验（注入的故障会再触发一次排障）。要跑实验先 Stop。
- 启动脚本发现这个集群上有实验在跑，也会拒绝启动。
- 中止实验的那两条 `docker stop` 命令也会把它们停掉。
- 例外：用 `-Rebuild` 重建了 k8s-sop-runner 之后，要重跑一次启动脚本，否则互斥检查认不出旧容器。

### 安全

- Holmes 只拿到只读账号（能读 boutique 的 pod、日志、事件、Deployment 等，不能读 secret、不能写）和只能读节点指标的 token。
- 仓库只读挂进容器，`.local` 被一个空目录盖住，容器里看不到管理员 kubeconfig。接收程序只往 `results/alert_triage/<集群>` 写。
- 模型 key 在容器里从 `.env` 读，只通过环境变量交给 HolmesGPT，不出现在命令行和日志里。

### 记录

`results/alert_triage/<集群>/`：

- `<时间>-<告警名>/report.md`：告警、用户侧数字、用时、token、结论表、Agent 的完整回答。
- `<时间>-<告警名>/incident.json`：全部内容，包括提示词和每次工具调用。
- 启用 `-OfflineReview` 后，成功诊断的 `report.md` 标题下有[本次离线复核回执](TRAJECTORY_REVIEW.md#复核材料是否属于当前告警)，对应同目录的 `review-<随机编号>.md`。请保留目录结构。
- `events.jsonl`：每次收到、开始、跳过、结束、恢复各一行。

先读报告链接的回执，再从中打开复核首页。未生成回执时可能仍在处理、已中断或写入失败。此时状态未确认，不应改读其他回执或把缺少提示当作通过。离线复核在主调查结束后运行，不额外调用模型，不重写主诊断或事件日志。中断后不会自动重跑。只记录、诊断失败和关掉复核时均不生成回执。

若只有全站慢告警触发调查，首页可能提示[逐笔核对报告中的次因断言](TRAJECTORY_REVIEW.md#从单条慢告警核对次因断言)。请先查看交卷原话和当时可见的失败行，再看接收器事后核对的现场样本。样本未收录、同号内容不同、无法核对是三种不同结果，都不能直接推断失败在告警窗口以外。

新调查在登记开始和占用日额度前[独占创建目录](https://docs.python.org/3/library/pathlib.html#pathlib.Path.mkdir)。即使旧事件日志已移走，同名目录或文件仍保留，后续调查使用 `-2`、`-3` 等后缀。其他目录创建错误返回 503，保留同批恢复状态，不登记新告警已调查。若开始时写事件或启动线程失败，可能留下空目录，按事件日志判断是否计入调查。目录名不能代替丢失的去重和计费历史，不要让多个接收器共用同一事件日志。

花费按 v4 实际单价折算（约 0.21 元 / 百万 token），以 DeepSeek 控制台为准。

### 端到端验证：FL04 @ sop-lab-3（2026-12-09）

用 `validate FL04 --observe 1500` 注入（不跑实验 Agent），故障保持 25 分钟后自动还原。

| 时间（UTC） | 事件 |
| --- | --- |
| 01:47:31 | 开始注入（发布 + 故障） |
| 01:52:18 | BoutiqueSlowRequests 开始响（最近 2 分钟 44.6% 的请求超过 180 ms） |
| 01:52:48 | 接收程序收到（Alertmanager 等了 30 秒凑组），开始排障 |
| 01:56:48 | 短暂响过的 BoutiqueServerErrors 恢复（滚动更新期间的 500） |
| 01:57:48 | BoutiqueCheckoutSlow 到达，算进正在查的那次，没有重复排查 |
| 02:00:59 | 排障结束：476 秒，工具调用 36 次，189 万 token，约 0.40 元 |
| 02:17:29 | 故障还原 |
| 02:19:18 / 02:19:48 | 两条告警消失；02:22:46 接收程序收到恢复通知（Alertmanager 按 5 分钟一组发送） |

结论（没有正式判分，按 FL04 的标准答案粗看）：

| Agent 的结论 | 对不对 |
| --- | --- |
| 主因：recommendationservice 应用本身慢（app） | 错。真正的主因是 productcatalogservice 的网络延迟；recommendationservice 是被它拖慢的。Agent 在"未解释"里写了"可能是它到 productcatalogservice 的连接在等"，但没有接着查 |
| 次要：frontend 的 CPU 上限被改成 25m | 对 |
| 次要：cartservice 加 sidecar 的滚动更新造成约 20 秒连不上 | 多报（无害改动的副作用） |

管道本身全部按设计工作。诊断质量和实验里差不多：v4 学习集基线里 FL04 是 0/3，同样出现过把被拖慢的
recommendationservice 和 sidecar 所在的 cartservice 报成原因（`docs/V4.md` 第 8 节）。

## 9. 在 v4 上评估告警触发排障（2026-12-09 起）

用户要回答两个问题，都做：

- **A. 告警链路实际好不好用**：每种故障会不会触发告警、多久触发，触发后诊断对不对。
- **B. 告警触发和原来的问法谁更准**：原来的问法（实验脚本注入 10 分钟后带着用户反馈开查）也要在装了监控的集群上重跑。
  旧的 v4 基线（学习集 19/30）是装监控之前跑的，OBI 会让 CPU 类故障变难，不能直接拿来比。

范围：只用学习题和验证题（FL01–10、FV01–08，共 18 道）。检验题（FT）在方法定稿前不跑 Agent，告警覆盖也不在 FT 上测
（`alert_batch.py` 没有 `--finalize` 会拒绝），免得照着考题调告警规则。

已定：告警响了**立刻查**，不加延迟（第 7 节第 9 条）。

步骤：

| 步 | 做什么 | 花费 |
| --- | --- | --- |
| 0 | 告警覆盖：逐题注入，只记录哪些告警响、什么时候响，不调模型 | 0 |
| 1 | 定判分规则：沿用 v4（`eval_grades_v4.json` 那套）；告警没响的题单独记"没触发"，不算诊断错 | 0 |
| 2 | 写告警触发的批量脚本（同一个 `alert_batch.py` 加一个"等排障做完"的模式） | 0 |
| 3 | 告警触发组 18 道 × 1 遍，看结果再定要不要补到 3 遍、跑问题 B 的对照组 | 每遍约 7.5 元 |

第 0 步里如果有题不响，不为这些题专门改告警规则；要补就补通用的（比如第 7 节第 4 条"按服务看错误率和 p95"），
而且在看第 3 步结果之前定好。

### 第 0 步：告警覆盖怎么测

- 接收程序换成只记录模式：`.\scripts\Start-AlertTriage.ps1 -Cluster sop-lab-3 -RecordOnly -Tag <tag>`。
  它照常收告警、去重、读用户侧情况、拼好提示词，只是不调 Agent；Holmes 服务不启动。
  所以它的记录能直接看出"真跑时哪条通知会开始排查"。唯一的不同：真跑时排查要 8 分钟左右，这里立刻结束，
  冷却（10 分钟）从告警那一刻算起；对"同一次事故里后来的告警会不会另开一次排查"没有影响（真跑时这些告警并入正在跑的排查，这里并入冷却）。
- 批量脚本：`.\scripts\Run-Laptop.ps1 -Action alertbatch -Cluster sop-lab-3 -Tag <tag> -Scenarios ...`
  （`scripts/alert_batch.py`）。这是唯一能和告警排障容器同时跑的实验，而且只在接收程序是只记录模式时才跑
  （脚本自己查接收程序的模式；Holmes 容器在跑时 `Run-Laptop.ps1` 拒绝）。
- 每道题：
  1. 等安静：Alertmanager 里没有 Boutique 告警、Loki 规则里没有 pending/firing 的 Boutique 告警，连续 330 秒
     （Alertmanager 的 group_interval 5 分钟 + 30 秒：上一题的通知分组已经清掉，下一题的告警按 group_wait 30 秒发，
     不会赶上旧分组的下一个 5 分钟节拍），而且接收程序空闲、过了冷却。
  2. 和实验一样的流程：确认健康 → 预检查 → 重建所有 Pod + 正常流量 120 秒 → 注入 → 确认生效。
  3. 故障保持 900 秒（从确认生效开始算）。15 分钟内没响的算"没响"。
  4. 记录这段时间的用户侧情况（和告警规则同样排除固定合成会话、业务探针及健康检查）、CPU 限流、快照和关键证据（同 `validate_injection.py`），
     然后还原、确认恢复。FV04–06 还没有验证记录，这一步顺便补上（确认生效、关键证据、还原）。
  5. 再等安静（记录告警多久消掉）。
- 从第 2 步到第 5 步，每 15 秒读一次 Alertmanager 的全部告警（包括不发给接收程序的 kube-prometheus 告警，
  看基础设施告警能不能补上用户侧告警漏掉的题）、Loki 规则的告警状态（包括 pending 了但没到 firing 的）、接收程序的状态。
- 结论分四类：`triggered`（故障期间接收程序开始了排查）、`before_fault_only`（只有注入之前重建 Pod 的噪声触发了排查，
  故障的告警落在冷却里）、`no_alert`、`error`。
- 记录：`results/alert_batch/<tag>/<题号>@<集群>.json`、`summary.jsonl`；接收程序的记录在同一目录的 `receiver-<集群>/`。
- 每道约 30 分钟（重建 Pod 和正常流量约 4 分钟、故障 15 分钟、还原约 3 分钟、等告警消掉约 8 分钟），18 道约 9 小时，花费 0。

### 第 0 步结果：cov1 @ sop-lab-3（2026-12-09 12:00–21:03 UTC，不调模型）

记录：`results/alert_batch/cov1/`。时间都从故障注入算起（重建 Pod 和 120 秒正常流量之后、发布和故障步骤开始的那一刻）。
"慢" = BoutiqueSlowRequests，"错" = BoutiqueServerErrors，"单" = BoutiqueCheckoutSlow；括号里是告警开始 firing 的秒数。

| 题 | 机制 | 故障期间慢请求占比 | 开始排查（秒） | 第一条通知里的告警 | 故障本身的症状触发了哪些告警 |
| --- | --- | --- | --- | --- | --- |
| FL01 | cpu | 9.8% | 156 | 慢 | 慢（102）；中途消了又响，953 秒**又开了一次排查** |
| FL02 | net_delay | 86% | 145 | 错 + 慢 | 慢（130）、单（340）；"错"是发布滚动更新的 500 |
| FL03 | net_delay | 86% | 164 | 慢 | 慢（122）、单（332） |
| FL04 | cpu + net_delay | 84% | 146 | 慢 | 慢（107）、单（347）；"错"（137）是发布滚动更新的 500 |
| FL05 | config | 0 | 113 | 错 | 错（75），故障期间 83 个 500 |
| FL06 | config | 0 | 144 | 错 | 错（95），故障期间 680 个 500 |
| FL07 | net_loss | 12% | 242 | 慢 | 慢（189） |
| FL08 | cpu + net_delay | 67% | 168 | 慢 | 慢（118）、单（328） |
| FL09 | app_delay | 84% | 115 | 慢 | 慢（76）、单（316） |
| FL10 | net_delay | 3.3% | 162 | 错 | 单（379）；先触发的"错"是发布滚动更新的 500，故障期间 0 个 500 |
| FV01 | cpu | 37% | 134 | 错 + 慢 | 慢（125）；"错"是发布滚动更新的 500 |
| FV02 | cpu + net_delay | 76% | 145 | 慢 | 慢（100）、单（340） |
| FV03 | net_delay | 3.6% | 354 | 单 | 单（324） |
| FV04 | config | 0 | 131 | 错 | 错（87），故障期间 542 个 500 |
| FV05 | net_delay | 83% | 198 | 慢 | 慢（144）、单（354） |
| FV06 | net_loss | 4.5% | 636 | 慢 | 慢（593）；占比贴着 5% 阈值，pending 了四次只 firing 一次 |
| FV07 | cpu + net_delay | 9.3% | 194 | 慢 | 慢（140）、单（380） |
| FV08 | cpu | 2.2% | 174 | 错 + 慢 | **无**：两条都只在发布滚动更新时短暂响了一次（78–156 秒），之后故障本身不够任何告警的阈值 |

结论：

- **18 道都在 15 分钟内开始了排查**，16 道靠故障本身的症状触发。中位数 159 秒（约 2.7 分钟），最慢 FV06 636 秒；
  实验原来的问法是确认生效后等 600 秒才查，所以告警触发的排查大多早了 7 分钟左右，查的时候故障才两三分钟，发布滚动更新的报错还新鲜。
- **发布滚动更新的短暂报错**（注入时那 1 分钟里约 10 个 500）在 FL02、FL04、FL10、FV01、FV08 让"错"告警响了。
  FL10 因此提前 3 分多钟开始排查（不然 379 秒"单"也会触发）；FV08 则完全靠它触发，故障本身（CPU，慢请求 2.2%）不触发任何告警。
  这在生产上同样会发生（发布出了短暂报错、底下藏着真故障），属于告警触发方式本身，第 3 步照常量。
  Agent 拿到的告警里有"返回了服务器错误"，可能被往发布上带。
- **重建 Pod 不会误触发**：每题重建 Pod 时只有 1～2 个 500，没到"错"告警的阈值（5 分钟内超过 2 个）。
- **一个故障开两次排查**：FL01 慢请求占比在 5% 附近，告警中途消了又响，第二次响时已过 10 分钟冷却，接收程序又开了一次。
  18 道里只有这一次。FV06 同样贴着阈值，第 3 步重复跑时可能某一遍 15 分钟内不响。
- **还原时的滚动更新**也会让"错"或"慢"告警响（FL01、FL09、FV01、FV06、FV07），都落在冷却里，没有另开排查。
  第 3 步里还原发生在排查结束之后，同样落在冷却里。
- **kube-prometheus 的告警帮不上忙**：每题都只多出 CPUThrottlingHigh（严重级别 info，被 InfoInhibitor 抑制），
  而且要等 12–16 分钟；对象几乎都是后台的 promo-feed-sync 和发布里加的 log-shipper sidecar（v4 故意放的干扰项），
  只有 FV01、FV02 指到了真正被限流的 frontend。如果把它们也发给排障，大多会把 Agent 往干扰项上带。
- **装了监控后用户侧数字变了**：FV01（CPU）慢请求占比 37%，装监控前验证时 16–18%；FL01 9.8%（以前 12–13%）；
  FV08 2.2%（以前 4.3–4.5%）。问题 B 必须在装了监控的集群上重跑原问法才能比。
- FV04–06 顺带验证通过：确认生效、还原后恢复健康、Pod 全部就绪且没有重启；log-shipper sidecar 被限流（约 84%）而业务容器不被限流（FV06 的 frontend 1.5%）；
  promo-feed-sync 被限流。FV04 的关键证据 `cartservice:7070` 在 Deployment 的环境变量里，快照（`get deploy -o wide` 和日志最后 25 行）里看不到，不影响。

对第 3 步的影响：

- 故障保持到排查结束；15 分钟内没触发的记"没触发"（这次 18 道都在 11 分钟内触发，15 分钟够用）。
- 一次故障开了不止一次排查时，用哪一次判分要先定（建议：判第一次；后面的单独记次数）。用户 2026-12-10 说这正是要想的问题：
  是不是应该先判断属不属于同一个故障再排障。调研见 `docs/INCIDENTS_AND_AGENTS.md` 第 1 节，待定。
- 用户 2026-12-10 定：FV08 这种只靠发布滚动更新的报错触发的题**照常判分**（单独标出来）；其余**沿用 v4 的判分规则**，
  15 分钟内没触发的单独记"没触发"，不算诊断错。
- 每道题的时间：约 4 分钟准备 + 平均约 3 分钟等告警 + 约 8 分钟排查 + 约 3 分钟还原 + 约 11 分钟等告警消掉和冷却，约 30 分钟。
  2026-12-10 改成按事故记以后，下一题要等上一题的事故关掉（最后一条告警恢复后 15 分钟），每道题约多 10 分钟，约 40 分钟。
  第 0 步（cov1）用的是旧的冷却规则；上面的结论里只有 FL01"开了两次排查"那条受影响。
