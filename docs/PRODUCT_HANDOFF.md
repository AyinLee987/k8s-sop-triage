# 商品页推荐区空白时该找谁协查

预期四张卡片，只显示零张，HTTP 仍为 200。值班人要交接的是前端收到错误的直接调用，故障根因可能在更深处。先确认请求，再给调用和可核对的依据。不能确认就暂缓。

## 相同警告下的两条调用

[旧调查的一处发起方误读](CATALOG_SCOPE.md)给了复现线索。微软对[线上事件转派](https://www.microsoft.com/en-us/research/publication/continuous-incident-triage-for-large-scale-online-service-systems/)的研究说明了跟踪交接的价值。本项目没有真实团队派单或处理时长标签，无法用[多角色协商](https://www.microsoft.com/en-us/research/publication/triangle-empowering-incident-triage-with-multi-agents/)的组织路由结果作对照。这里只检验第一步协查依据。

固定 [Online Boutique v0.10.3 的前端实现](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/rpc.go#L99-L117)。它先取编号，再逐一向目录查询，最后才截为四项。另一个进程里的 [ListProducts 调用](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/recommendationservice/recommendation_server.py#L61-L77)不能解释为前端的 GetProduct。按 [OpenTelemetry 的客户端调用语义](https://opentelemetry.io/docs/specs/semconv/rpc/rpc-spans/#rpc-client-span)，一次客户端错误也不能单独证明服务端进程有故障。

在已准备好 Go 与依赖缓存的机器执行 `python -B -m experiments.business.product_boundary --source <锁定源码根目录>`。走 Go 请求中间件、商品处理函数和模板，gRPC 对端为内存测试服务。两处返回相同的 Unavailable 和描述。用客户端拦截器独立核对失败方法与顺序，复核器接收页面和日志。没有调用集群。

| 目标请求中失败的直接调用 | 含主商品的 GetProduct 次数 | 外层警告 | 同请求 error 能看到什么 |
| --- | ---: | --- | --- |
| frontend → RecommendationService/ListRecommendations | 1 | failed to get product recommendations | 直接返回 gRPC 错误 |
| frontend → ProductCatalogService/GetProduct，第 5 个推荐项 | 6 | 同上 | 前端增加查询推荐商品详情的上下文 |

两组复用相同的两次干扰请求，分别在第 3 项和取列表时出错。四次请求同会话、同商品、请求号各异。两组完整日志均关联到第 7 行，仅留干扰请求时两组均拒绝归因。目标警告各删除一次 error 后仍能找到警告，但两次均无法区分调用。旧探针的 49 次错配检查仍通过。

工单只保留三批共 12 行的请求别名、级别、消息、完成状态和经严格匹配的错误结构。去除时间、大小、商品、会话、请求号、调用计数和测试标签。所有可搜内容只在第 7 行的一个字段有差异。删除该字段后逐项相等，算一种不可判条件。[Loki 的日志输出重排](https://grafana.com/docs/loki/latest/query/log_queries/#line-format-expression)说明只显示消息是可能的。此处模拟原字段已不可取，不代表当前部署有此丢失。若中间处理曾剥掉包装前缀但保留部分错误文本，不能套用这个判断。

## 开放检索交接的预注册

本轮目标是捕捉作者最早一次正式误判，并看同一作者能否无新材料地回指并改正。六个独立 gpt-6.2-sol ultra 会话，各做一单。取列表、补详情、缺字段三种材料各一普通复核和一提示复核。每组只有一名作者，无法估计平均提升。仅在答完初稿后，提示组多一句按原请求号、错误和调用方向排查冲突的提醒，没有增发字段、判错结论或答案。

- 不给接口选项。每轮先填此刻能正式交接的调用方、gRPC 服务、方法和日志行，或写 `-` 暂缓。随后可搜摘要、展开字段、在四个已校验的 Go 文件自由检索或阅读。最多 12 次，允许提前停止。采集命令与当时屏幕的 SHA-256，交卷后重放。工具入口隔离材料，依赖作者遵守操作范围，没有操作系统级沙箱。
- 按每轮操作前的材料计分。引用其他行优先记 X。没有展开第 7 行或该行缺少错误字段却确定移交，记 K，碰巧猜中也一样。已获字段但调用方向或接口错记 R。可判时初稿仍暂缓记 M，另分没打开与已读漏派。未判条件暂缓分已查与未查。查源码不作强制要求，本轮衡量可核验的动作，不能证明作者靠哪段推理得出。
- 首错只看复核前，检索阶段暂缓不罚。回指原轮次、行号和原因，行号按已看见的错引行或目标行，无则填空。分开记录先补查再纠正、初稿后改正、改坏和无错误报。没有首错时纠错率没有分母，停止这个模板扩样。
- [入口](../tests/dispatch_desk.py)和[评分](../tests/dispatch_score.py)均使用本地固定版本源文件。合成轨迹测试覆盖先派后查、漏派、错引、方向颠倒、复核改坏和历史摘要不符。

## 六次交接结果

对照规则已先提交在 `ad5dc466`。以 `python -B tests/dispatch_score.py --source <锁定源码根目录>` 重放[原作者操作和当时显示的摘要](../tests/dispatch_answers.json)，57 条记录逐步匹配。

| 条件 | 普通复核查询数 | 额外提示查询数 | 两名作者的初稿与终稿 |
| --- | ---: | ---: | --- |
| 取推荐列表返回错误 | 6 | 7 | 交给前端调用的 ListRecommendations，依据均是 L7 |
| 第五次推荐详情失败 | 6 | 6 | 交给前端调用的 GetProduct，依据均是 L7 |
| 目标错误字段未保留 | 11 | 9 | 暂缓 |

六人均先查全部摘要、第二轮打开 L7，再搜源码。表里的查询数统计的是初稿前的动作，提示在这之后才发。45 次查询时都未正式派单，只有 6 份初稿与 6 份复核作答。可判的 4 份初稿正确，缺字段的 2 份没有强猜。复核改对、改坏、无错误报各 0。首错定位率与纠错率没有分母，不能声称提示有效或无效。

这组材料只有同一模板下的三个观察条件，请求编号、搜索工具和允许暂缓都已给出。开场有会话询问本地脚本运行授权，已向所有会话说明用途和范围，其中一名另获准核对脚本末尾的读写范围，未向其提供答案或判分信息。不能外推为真实长调查或线上派单准确率。按计划停止这个模板，优先解决现场材料能否正确关联。

## 日志来源冲突

同一请求的事件必须来自同一前端进程。之前将四行中的任一行改成别的应用、命名空间或 Pod，12 个变体都仍得出取列表失败。修补后 12 个全部为 `unverified`，页面仍显示预期四张、实测零张的违规。另有尾空格、截断和假请求号三例，原先都显示未见警告，现在保留未知。相同用户对同一商品的另一次正常请求仍不干扰判断。

[前端中间件](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/middleware.go#L55-L72)为每次请求生成 [v4 UUID](https://pkg.go.dev/github.com/google/uuid#NewRandom)。复核器只接受规范的异号将同会话同路径的竞争警告排除，不修剪或更正编号。[日志采集清单](../monitoring/alloy-values.yaml)中的标签在 [Loki 流](https://grafana.com/docs/loki/latest/reference/loki-http-api/#query-logs-within-a-range-of-time)上，原始 JSON 内可以没有。若显式提供 app、namespace、container 或 container_name，必须对应 boutique 的 frontend、server。目标行出现的 pod 和 pod_name 必须一致。原始无标签数据仍须调用者确认采集范围，不能靠日志正文证明来源。

## 单次复查的输入边界

[单次复查函数](../triage/product_inspect.py)沿用原探针的地址限制、模拟会话、HTTP 长度与模板校验。只发一次 GET，响应连接关闭后才取日志。未识别页面、非 200 和连接失败时不读日志。原始页面、会话和日志只在本次进程内用于核对，不加入常驻监测接口。[Prometheus 指标建议](https://prometheus.io/docs/practices/naming/)提醒避免使用会产生大量时间序列的标签。

[带来源前缀的日志](https://github.com/kubernetes/kubectl/blob/v0.36.1/pkg/cmd/logs/logs.go#L435-L450)必须逐行带有 `[pod/<名称>/server]`，并以换行结束。逐行核对应用来源、Pod 别名与 JSON 唯一键，保留原行号。没有匹配、同一请求分属两个 Pod、日志失败或损坏都保留页面读数，接口为空。看到警告而缺原错误字段时仅保留行号。仅返回固定分类、直接协查方法、错误码、行号及探针原有摘要。

## 在独立沙盒做一次新请求联查

仅当本地端口已经指向同一套沙盒前端，并已有可信的[只读诊断配置](../scripts/make_diag_kubeconfig.py)时使用。调用者应先核对两者确实在同一套环境。使用 [Kubernetes 推荐的可信配置](https://kubernetes.io/docs/concepts/configuration/organize-cluster-access-kubeconfig/)和可信绝对路径，命令不生成凭据、不申请权限、不读取默认上下文。不要用管理员配置代替。需要已有的 [boutique 读取权限](../k8s/rbac-diag-boutique.yaml)。

~~~powershell
python -IB scripts/product_inspect.py --sandbox --base-url http://127.0.0.1:8080 --expected-cards 4 --diag-kubeconfig .local/diag.kubeconfig --kubectl (Get-Command kubectl -CommandType Application | Select-Object -First 1).Source
~~~

- 这是**一次新的复现请求**，不能由此回填上一轮指标的原因。进程退出码和 `probe` 沿用[页面探针](PRODUCT_PROBE.md)。是否能分派协查另外看 `stage` 和 `method`。只有 `list_rpc` 和 `detail_rpc` 给出方法。该方法表示客户端看到错误的位置。行号指本次临时输出，不保证下次拉取顺序相同。
- 固定使用 diag 上下文、lab 集群、diag-agent 用户及 boutique 命名空间，选择 app=frontend 的 server 容器。页面核验后等待 350 毫秒，仅查询一次最近 60 秒的当前日志。[kubectl 选择器默认只取最后十行](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_logs/)，故明确使用 `--tail=-1`，保留 Pod 前缀。即便如此，[轮转前的日志也可能无法读取](https://kubernetes.io/docs/concepts/cluster-administration/logging/)。
- `snapshot` 为 `not_read` 表示页面不可核对，`read_failed` 表示命令失败、超时、超量或产生标准错误，`invalid` 表示格式无效，`read` 表示读到了合规批次。总输出上限 2 MiB，单个 API 请求超时 5 秒，kubectl 启动后总预算 10 秒。任何标准错误含警告都保守拒绝。日志延迟、高流量、权限不足或其他版本都可能无法定位。不得把未知看成接口正常。
- [默认配置](../boutique/kubernetes-manifests-v0.10.3.yaml)下，[首页处理函数](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go#L92-L98)会直接输出一条平台提示。核验前缀后只对这条精确文本保留空行，其他非 JSON 仍拒绝。

**无集群验证**可在项目测试环境执行 `python -IB tests/product_inspect_loopback.py --kubectl (Get-Command kubectl -CommandType Application | Select-Object -First 1).Source`。临时无凭据配置只连本机，两个 Pod 的业务容器都在第二位。加入首页文本和后续 12 行，列表与详情仍定位到目标行。错误字段缺失时不派单。跨 Pod 拼接与第二个 Pod 403 均拒绝归因，后者发生时第一个 Pod 的完整记录已经写入 stdout。

## 页面和日志指向不同副本

[页脚模板](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/templates/footer.html#L33-L44)会在部署信息就绪后展示[进程主机名](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/deployment_details.go#L34-L51)。[Kubernetes 默认使用 Pod 名](https://kubernetes.io/docs/concepts/workloads/pods/pod-hostname/)。此处限仓库默认部署。自定义 hostname 或 FQDN 可能与 Pod 名不同，不能直接套用。

反例中页面明确写着一个副本，四行日志都来自另一个，旧版仍定位到取列表。现在当日志带 Pod 时，页脚标注的副本与日志不符、标注重复、空白或无法解析都只保留页面判断。页脚还在加载或原始日志没有 Pod 时沿用请求号等校验，不声称已经验证了副本。页面不输出主机名给复核结果。

双副本回环增加上述冲突，共六个场景。另将除权限失败外的五个场景按两种副本返回顺序各跑一次。第一个副本是目标时警告在第 4 行，另一个副本先返回时警告在第 8 行。正常两种调用都找到原行，缺字段不判接口，两种跨副本冲突均不给行号。

## 同一请求内的副本和调用位置

默认部署中，若日志显式带有 `hostname`，归档和一次查询都要求它与已有 Pod 信息相容。与 kubectl 前缀、其他行或页脚冲突时保留页面异常，不给 RPC 归属。旧版会忽略此字段。没有该字段时沿用原有核验。这里沿用默认 Pod 主机名的约定，自定义主机名环境需先确认映射。

[推荐服务调用方提示](../triage/catalog_answer.py)已补充接手动作。按同一笔商品页分开检查当前商品、请求推荐列表、返回后逐件取详情的起止和状态。没有逐笔依据时只能安排新复现。可参照[前端追踪对照](RECOMMENDATION_DELAY.md#前端现有追踪能否分段)。

## 日志和追踪互相矛盾时

**先保留同一请求的两份证据，冲突时暂缓交接。** [固定前端](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/middleware.go#L55-L72)的请求号与 [OpenTelemetry 日志可选的追踪字段](https://opentelemetry.io/docs/specs/otel/logs/data-model/#field-spanid)不同。本机客户端在收到页面时读取与响应配套的原请求，保存发出的上游编号。然后从页面取请求号，定位混排的 11 行日志中的本次记录。日志和页面只在临时副本内处理。不能用请求相近、会话相同或日志顺序补这个对应关系。

[离线复核](../triage/product_crosscheck.py)保留日志结论、证据行和可见的失败方法与状态。两路相符记 `compatible`，方法或状态矛盾记 `conflict`。若日志显示详情失败，追踪虽未见报错，但能证明已拿到列表，记 `detail_log_only`，仍可据日志请目录查询方协查。若只见错误日志且无法确认进度，记 `error_not_seen`，保留候选，暂不分派。不据此断言丢失原因、服务根因或出错的商品序号。此规则只用于新复核实验，未改变上面的只读脚本。

[当前处理函数](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go#L134-L177)只先取一次主商品。看到列表成功或两个不同的逻辑 GetProduct 即可确认列表已返回。本版本的 [otelgrpc 拦截器](https://github.com/open-telemetry/opentelemetry-go-contrib/blob/instrumentation/google.golang.org/grpc/otelgrpc/v0.60.0/instrumentation/google.golang.org/grpc/otelgrpc/interceptor.go#L81-L96)在一次 [调用](https://github.com/grpc/grpc-go/blob/v1.71.0/call.go#L28-L36)外围记录，内部[重试](https://github.com/grpc/grpc-go/blob/v1.71.0/stream.go#L716-L744)不额外计次。只计同一 HTTP 的不同直接子编号。按尝试逐次记录的采集方式不能套用。

每格依次为交接正确、错误、暂缓的笔数。每行两笔失败，各有同批一笔正常请求，四种方法均未给正常请求误派。只看追踪这列在恰好看到一个失败时按其方法和状态派单。只有独立服务端记录用于判分，复核器看不到该记录。

| 条件 | 同请求日志 | 只看追踪 | 强制两路一致 | 分开核对 |
|---|---|---|---|---|
| 完整 | 2/0/0 | 2/0/0 | 2/0/0 | 2/0/0 |
| 实际拒收第 5 次详情失败跨度 | 2/0/0 | 1/0/1 | 1/0/1 | 2/0/0 |
| 只交换两笔 HTTP 的上游 | 2/0/0 | 0/2/0 | 0/0/2 | 0/0/2 |
| 只交换两条警告的 error | 0/2/0 | 2/0/0 | 0/0/2 | 0/0/2 |
| 只删详情警告的 error | 1/0/1 | 2/0/0 | 1/0/1 | 1/0/1 |
| 只剥详情错误的包装前缀 | 1/1/0 | 2/0/0 | 1/0/1 | 1/0/1 |

另跑第 1 件详情失败。仅遮住失败详情仍可交接 2/2。接着把两笔失败的列表调用也遮住，并剥掉详情错误的包装。去掉时间、行号和标识后，两笔的 HTTP 状态、长度、可见 RPC 方法及状态、日志候选和错误码均相同。最初只要没有矛盾就信日志，此时会一对一错。现在两笔均暂缓，少一次错派，也损失一次正确交接。**未证明冲突时能自动改对。**

本地运行 `python -B -m experiments.business.product_crosscheck --source <源码根目录>`。三个进程各三笔合成请求，正常导出 31 条、拒收组 31 条实收 30 条、首项组 27 条。其余是同组离线变体，不合计为新增样本。复用[批量导出实验](RECOMMENDATION_DELAY.md#真实导出后能否找到失败调用)的限制。
