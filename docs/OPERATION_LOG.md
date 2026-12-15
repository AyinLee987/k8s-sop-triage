# 给测试前端的完成日志补一个操作标识

**日常合成压测可先试 paired。** 一个请求方向的操作标识配合逐跳响应号，就能发现本轮所有单侧错配。该模式不用部署追踪采集器。若要评价两条记录同时错配的风险，再用 traced 做独立对照。这里的方案已在回环环境验证，现有集群和历史报告均未改动。

| 模式 | 前端每条完成日志新增内容 | 压测客户端 | 采集器 |
|---|---|---|---|
| single | 一项操作摘要 | 在顶层调用附带 traceparent，保留原始请求事件 | 无 |
| paired | 同上 | 另记每一跳响应头返回的前端请求号摘要 | 无 |
| traced | 操作摘要及对应的服务端 span 摘要 | 同 paired | 接收 HTTP server spans，按事件里的 trace 和 parent 核对 |

所有模式都保留原来的自动跳转和每次顶层操作的统计方式。single 无需观察压测库内部每一跳的响应。paired 和 traced 才启用逐跳捕获。运行 single、paired 时，程序还会检查临时目录里没有接收器二进制、接收器日志或追踪导出文件。

## 在哪里加字段

[临时负载客户端](../experiments/business/overlay/journey_client.py)每个任务使用一个随机 trace，每次顶层 HTTP 操作使用一个独立的客户端 parent。两者按 [W3C traceparent](https://www.w3.org/TR/trace-context/#traceparent-header) 的版本 00 格式随请求一起发出。固定版客户端在同源 302 跳转时保留这个头。

[一次性前端改动](../experiments/business/journey.py)只在原请求处理耗时已取样后给完成日志加上 lab.operation。其他业务消息和开始行保持原样。[计算函数](../experiments/business/overlay/journey_operation.go)只处理指定的合成测试会话，核验唯一的入站请求头及上下文，使用固定前缀和原始 trace、parent 字节做 SHA-256。这个摘要会在同一次加购 POST 与跳转 GET 上重复出现，前端原有的 http.req.id 则各不相同。不能把两条完成行当成两次加购。直接查看购物车则有另一个操作摘要。

[操作核对](../triage/operation_log.py)只读完成行的标识、方法、路径和状态。它可以在完全乱序、没有时间戳或会话的情况下工作。重复的请求号、缺跳、新增重试、未知操作或不符的状态组合会使核对失败。密钥和签名均未参与，摘要只用来关联，无法证明输入可信。不要将每次都不同的摘要放入 Prometheus 指标标签。

## 同一对请求分别修改一项、两项和三项

独立运行 single 与 paired 各 5 批，每批 9 个并发任务。两次都核对了 95 条前端完成行，分别检查了 180 对失败请求。两次均未启动采集器。单看完成行的操作标识，交换两笔同为 GET /cart 500 的标识后，180 对都仍然自洽。paired 同时核对客户端响应号后，无论只改操作标识还是只改响应号，都能发现所有交换。两者一起换成相同错误归属，180 对都无法识别。

为避免两次运行的调度和时间精度影响比较，再用 traced 模式的同一批数据分别启用各项检查。这次有 10 批、90 个并发任务、190 条服务端完成行、360 对失败请求。以下数字是**错配后仍能通过的组合数**。每个变体只改临时内存中的对应字段，失去的身份关系由保留的合成会话单独核实。

| 核对材料 | 调换的字段 | 尝试数 | 仍通过 |
|---|---|---:|---:|
| 仅前端操作摘要 | 操作摘要 | 360 | 360 |
| 前端操作摘要和客户端响应号 | 任意一项 | 720 | 0 |
| 前端操作摘要和客户端响应号 | 两项同时换 | 360 | 360 |
| 服务端追踪和客户端响应号 | 两项同时换 | 360 | 140 |
| 前端操作摘要、服务端追踪和客户端响应号 | 任意一项 | 1080 | 0 |
| 同上 | 任意两项 | 1080 | 0 |
| 同上 | 三项一起换 | 360 | 140 |

三项一起交换仍有 140 对通过，其中 14 对把直接查看与跳转互换。前端入站标识与追踪存在共同来源，真实采集端如有共同故障，不能保证表现等同于分别改动导出列的实验。三项都一致时也仍需区分 HTTP 失败和写入结果。四次单独对照中，写入前失败和写入后返回错误的操作路径完全相同，实际订单却分别为零件和两件商品。

这批数据没有测量集群运行成本、延迟增量、线上错配概率或模型提分。标识使[原先无法由累计表区分的情况](LOCUST_CART.md)可以在新采集中逐笔复核。仍需为共享会话、多实例、跨域跳转、认证和重试等场景另行验证。

## 复验

先按[任务实验](CHECKOUT_JOURNEY.md)准备固定源文件、独立客户端和本地构建缓存。在仓库根目录运行[对照入口](../experiments/business/operation_trial.py)。要求输出文件此前不存在。

~~~powershell
python -B -m experiments.business.operation_trial --source $source --client-python $client --mode single --repeats 5 --out "$env:TEMP\operations-single.json"
python -B -m experiments.business.operation_trial --source $source --client-python $client --mode paired --repeats 5 --out "$env:TEMP\operations-paired.json"
python -B -m experiments.business.operation_trial --source $source --client-python $client --mode traced --repeats 10 --out "$env:TEMP\operations-traced.json"
python -m pytest tests/test_operation_log.py tests/test_operation_trial.py
~~~

结果中 same 为两笔同属直接查看或同属加购跳转，different 为跨类别。exchanges 字段统计仍通过的次数。按批独立计算，不能用模拟交换次数代替真实用户数。另见[缺页时如何补查](HTTP_RECOVERY.md)。
