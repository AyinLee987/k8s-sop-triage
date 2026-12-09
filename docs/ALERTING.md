# 告警接入（2026-12-08 起）

目标：用 Alertmanager 当事件管道，一端接实验集群，另一端接排障 Agent（HolmesGPT + v4 提示词 + SOP），
做到故障自动发现、自动触发排障。用户定的做法：

- C 方案：装 kube-prometheus-stack；哪个集群做实验就装到哪个集群（tiktok-k8s-lab、sop-lab-2、sop-lab-3）。
- 用开源方案：自己部署 Holmes 的 HTTP 服务 + 自己写一个接收告警的小程序，不用 Robusta SaaS
  （Robusta 的告警自动排障只在 SaaS 和商业自托管版里有，开源版不调 Holmes）。
- 排障结论先存本地文件。
- 自动触发的模型花费不用事先报价。
- 装 Loki（更贴近生产）；允许 Prometheus 读全集群、读控制面组件的指标。

目前做完的：监控栈装在 sop-lab-3 上，用 FL04 验证过告警能按时响、能自动消失；
给 boutique 加了 eBPF 请求指标（OBI）。还没做：Holmes HTTP 服务和接收程序、另外两个集群。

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

Online Boutique 本身不出指标，但前端每个请求都打一行日志（`request complete`，带耗时和状态码），
实验脚本算用户侧数字用的也是这些行（`triage/remediate.py` 的 `observe()`）。所以先用 LogQL 在 Loki 里写规则，
排除方式和 `observe()` 一样：不算 v4 背景负载的两个固定会话，不算支付服务按卡种拒收的 500。

| 告警 | 条件 | 持续 |
| --- | --- | --- |
| BoutiqueSlowRequests | 最近 2 分钟超过 180ms 的请求占比 > 5%（健康时没有请求超过 180ms） | 1 分钟 |
| BoutiqueServerErrors | 最近 5 分钟的 500 个数（去掉拒收卡种）> 2 | 1 分钟 |
| BoutiqueCheckoutSlow | 最近 5 分钟下单请求耗时中位数 > 200ms | 2 分钟 |

触发排障只用这三条用户侧告警。默认规则里的 CPUThrottlingHigh、KubePodNotReady 等只当背景。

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
- 指标从 pod 的 9090 端口给 Prometheus 抓（ServiceMonitor），不往外发 OTLP。

能拿到的指标（都带 deployment、pod、方法名、状态码）：

| 指标 | 内容 |
| --- | --- |
| `http_server_request_duration_seconds` | frontend 每个路由的耗时和状态码 |
| `rpc_server_call_duration_seconds` | 每个后端服务每个 gRPC 方法自己算的耗时 |
| `rpc_client_call_duration_seconds` | 调用方看到的耗时 |
| `db_client_operation_duration_seconds` | cartservice 访问 redis（HMGET、HMSET…） |
| `http_client_request_duration_seconds` | loadgenerator 和 v4 背景负载发出的请求 |

### sop-lab-3 上的试验（2026-12-08）

| 检查 | 结果 |
| --- | --- |
| WSL2 + kind 能不能跑 | 能。内核 6.18 有 BTF；节点里有 tracefs、debugfs |
| 10 个服务都有数据 | 有，加上 cartservice 访问 redis |
| 网络延迟看不看得到 | **看得到。** FL04 时 frontend 调 GetProduct 的中位数 199ms，productcatalogservice 自己算的只有 2.5ms，差出来的就是网络；ListProducts 同样（181ms 对 2.5ms） |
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

试完装回原配置（开 Go 钩子，`monitoring/obi-values.yaml`）。

## 6. 对实验的影响

- 装了监控以后实验环境变了（多了 monitoring 命名空间、控制面绑定地址、OBI 的内核钩子），v4 之前的成绩不能直接和之后比；
  正式比较前要在装好监控的集群上重测基线。
- 实验脚本只管 boutique 命名空间，monitoring 不受清场、注入、还原影响。
- 现在 Agent 的账号和工具都没变，看不到 Prometheus 和 Loki。如果以后给 Agent 查（更像生产）：
  - 网络类题会变简单很多（OBI 直接指出哪一跳慢），要当新的组单独测；
  - Loki 保留 48 小时，Agent 能翻到上一轮实验的故障日志和事件（相当于 E-021 的泄漏），要把能查的时间限制在本轮注入之后。

## 7. 待办

1. 部署 Holmes HTTP 服务（0.46.0，只读账号，带 SOP）和接收程序：Alertmanager webhook → `/api/chat`（v4 提示词），
   只把 Boutique* 告警发去排障，每个集群同时只排一个，结果写本地文件。
2. promo-feed-sync 的 CPUThrottlingHigh：静默或排除。
3. OBI 开销：关 Go 钩子能把 Go 服务的开销减半（第 5 节），代价是发给两个 Node.js 服务的调用认不出方法名。要定：开钩子、关钩子，
   还是跑实验时不装 OBI、只在演示告警链路时装。
4. 用 OBI 指标补告警：每个服务的错误率、p95 耗时、调用方和服务端耗时差（网络）。
5. 装到 sop-lab-2 和 tiktok-k8s-lab。
6. 装好监控后重测实验基线。
7. 决定 Prometheus / Loki / OBI 要不要给 Agent 查（见第 6 节）。
