# 九笔购物车读取同时报错，怎么查到具体操作

**先定位客户端发起的操作，再独立核实写入。** 在本地的十批并发实验中，前端的 90 次 GET /cart 500 有 50 次来自单独查看，40 次来自加购跳转。其中 20 次跳转失败后，同一个客户端任务仍提交了订单并收到 HTTP 200。四批的九笔请求在前端追踪记录中结束时间完全相同。

这验证了一种可供排障工具使用的观测方法。历史 FL10-r3 只有[压测累计表](LOCUST_CART.md)及若干前端日志，缺少两侧共同标识。不能用这 90 个新任务去补写历史答案。

## 两种关联各自需要什么

| 追踪来源 | 新增的观测 | 能检查的关系 |
|---|---|---|
| 客户端与前端 OTLP | 每个任务一个新 trace，每个顶层调用独立生成 parent，收集现有前端 HTTP server span | 同一顶层操作中的所有 HTTP 请求。每一步有方法、路径、状态和相对顺序 |
| 客户端与前端访问日志 | 前端把自己生成的请求号随响应带回。客户端在自动跳转前逐次记录响应号 | 精确指出前端哪次请求返回了 302，哪次返回了 500。单独运行这个关联逻辑无需 trace、会话或时间 |
| 双方核对 | 在前端访问日志同时记录对应的服务端 span 摘要 | 独立分组后核对每一步对应的服务端请求，缺失、冲突、多余都停止归因 |
| 评测方留存 | 每个任务使用单独的合成会话，按会话核对原始请求顺序。四次单独对照另查购物车操作和订单明细 | 发现两个来源恰好给出同一种错配。业务结果另行取证 |

采用 Online Boutique v0.10.3 的[原始任务](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/loadgenerator/locustfile.py#L45-L92)。[前端](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/main.go#L106-L116)已支持 [W3C Trace Context](https://www.w3.org/TR/trace-context/#traceparent-header)。[中间件](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/middleware.go#L54-L77)为每次请求生成新的 http.req.id。两个额外的前端字段只加在一次性编译的副本上，不改原始源码目录、集群或常规排障流程。

[客户端](../experiments/business/overlay/journey_client.py)只在此实验中启用观测。使用单独的随机源，不受负载脚本固定种子影响。通过 Locust 2.33.2 真实 FastHttpUser 和 [geventhttpclient 2.3.3 的自动跳转](https://github.com/geventhttpclient/geventhttpclient/blob/2.3.3/src/geventhttpclient/useragent.py#L360-L399)执行。该版本对本机同源请求保留原有 traceparent。逐跳捕获依赖该版本的内部接口，升级后需重新验证。生产流量的跨域跳转、网关重写和其他客户端不在本次实验内。

## 一次失败的加购在三处如何表示

| 客户端记账 | 前端处理 | 关联依据 |
|---|---|---|
| GET /product 200 | GET /product 200 | 顶层操作一，响应号 A |
| POST /cart 500 | POST /cart 302，随后 GET /cart 500 | 两个 server span 共用操作二的 parent，各有独立的 span ID 和响应号 B、C |
| POST /cart/checkout 200 | POST /cart/checkout 200 | 同一任务内另起操作三，响应号 D |

在这个版本中两次跳转相关请求是同一客户端操作的子请求。若要求 GET 的父标识等于前端 POST 的 span ID，会漏掉真实关联。没有自动重定向时，直接查看购物车只对应一个响应号。

[链路核对](../triage/http_links.py)按 trace 和 parent 配对，检查允许的请求序列及状态。只有一台前端，串行任务内的时间倒置或重叠会导致弃权。接收先后、跨任务时间距离、耗时相似度都不能用来补齐缺失的关联。[响应号核对](../triage/http_receipts.py)仅使用独立的响应列表和打乱顺序的前端条目。[交叉核对](../triage/http_check.py)要求每步指向相同的服务端请求。三个模块均看不到用户会话、注入的故障、写入结果和正确答案。

## 十批实验

[临时购物车依赖](../experiments/business/overlay/journey_gate.go)让五个直接查看、两个单独加购、两个下单任务的购物车读取同时等待。每个加购和下单任务先走真实商品页与成功写入。九个会话都到达才同时让这次读取失败，超时、取消或撤销均不能记为完整实验。每批新建会话和独立压测进程。控制文件只在批次内有效，等全部任务退出后再开启下一批，50 毫秒轮询间隙内瞬间撤销又开启可能无法观察到。

共 150 条客户端请求记录和 190 条前端记录，全部通过逐跳、逆序重放及保留会话核验。每批九次失败的结束时刻跨度为 0 至约 1.046 毫秒。表中每行都是在同一次采集的副本上更改字段，不会再次发送请求。每批枚举九笔失败中的每个无序对，合计 360 对。

| 修改了哪一部分 | 试验数 | 仅看被修改的那一侧仍能通过 | 同时核对两种关联仍能通过 |
|---|---:|---:|---:|
| 删除一个服务端 span | 190 | 0 | 0 |
| 多出一个新 ID 的同类请求 | 190 | 0 | 0 |
| 只交换两笔失败的 trace 与 parent 归属 | 360 | 149 | 0 |
| 只交换对应的客户端响应号 | 360 | 360 | 0 |
| 两侧同时换成相同的错误归属 | 360 | 追踪侧 149，响应号侧 360 | 149 |

其中 200 对跨越直接查看和加购跳转。交换两侧后仍有 23 对会把失败分到另一类操作。其余 160 对交换同类操作，仍有 126 对会指错具体请求。保留会话能发现这些错误。**两个来源同时受影响时，互相吻合不足以验证归属。** 具体通过数随调度和时间精度变化。每个变体都复用同一批输入，不能把变体数量当成独立事件数量或线上发生率。

## 找到了失败请求，还能说到哪一步

四次单独对照都执行原始 checkout。写入前失败和写入后返回错误，对外都只有一次 POST /cart 500，随后 POST /cart/checkout 200。前者没有成功写入，订单为零件商品。后者成功写入，订单为两件。跳转失败时为 POST 302 后 GET 500，订单也有两件。正常对照为 POST 302 后 GET 200，同样有两件。空订单会出现模拟运费，完整对照见[加购与订单实验](CHECKOUT_JOURNEY.md)。

复核 Agent 可以据此区分失败位于哪个 HTTP 请求，报告应分别列出起始操作、失败响应和是否另见下单。写入是否生效、是否正确履约仍需独立记录。无法还原请求时保留未知，不自动重试购物或支付。

## 本机复现

启用追踪的临时构建已[单独连接收集器](CHARGE_TIMING.md#为什么单独连接追踪收集器)，避免每次上报都产生一条新的待发送记录。原有业务追踪和未启用追踪的构建路径保持不变。

按[任务实验](CHECKOUT_JOURNEY.md)准备固定的源文件、Go 和 .NET 依赖缓存及独立压测 Python 环境。在仓库根目录执行以下命令，输出文件须为新路径。

~~~powershell
python -B -m experiments.business.journey_trace --source $source --client-python $client --repeats 10 --out "$env:TEMP\cart-links.json"
python -m pytest tests/test_http_links.py tests/test_http_receipts.py tests/test_journey_trace.py tests/test_journey.py tests/test_business_rpc.py
~~~

[实验入口](../experiments/business/journey_trace.py)使用临时目录和本机回环地址。Go 测试及服务编译使用离线缓存。模拟依赖不连接真实支付或信箱。HTTP 只接受固定版已核对的 OTLP 属性。采集文件含临时摘要，结束后随目录清理。结果只保留对照、汇总、相对时间和源文件版本信息。结果带有答案，应留给评测方。单独运行 Python 单测不需要启动任何服务。
