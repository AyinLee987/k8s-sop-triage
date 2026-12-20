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
