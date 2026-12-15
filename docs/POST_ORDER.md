# 结账返回 500 时订单处于哪一步

有三种本地实验都会让浏览器收到 HTTP 500。只看前端错误率，三者无法区分。结合支付和发货的结果，可以避免错误地重试已经生效的请求。

| 干预点 | 结账 HTTP | 模拟 Charge 成功次数 | 前端收到 PlaceOrder 成功结果 | 同会话购物车行数 |
|---|---:|---:|---|---:|
| P00 正常 | 200 | 1 | 是 | 0 |
| P01 结账时取运费报价失败 | 500 | 0 | 否 | 1 |
| P02 模拟扣款返回成功后发货失败 | 500 | 1 | 否 | 1 |
| P03 下单成功后前端读取币种失败 | 500 | 1 | 是 | 0 |

P01 和 P02 的购物车都还有商品。即便再读一次购物车，也无法确定扣款结果。P03 的确认页没有显示成功，订单却已完成。在本实验里，三种失败的探针状态都为 `failed`，同时标记 `checkout_unconfirmed`。该标记只提醒核对，不推断扣款或订单结果。

## 调查时的顺序

1. 先确定具体的 POST /cart/checkout 请求及其会话。区分结账前加购、结账请求本身以及随后的购物车读取。
2. 核对相同请求的 `order placed`、`request error` 和 `request complete`。前端收到下单成功结果后才写入第一条。缺少该行可能来自日志采集或过滤，不能证明下单失败。
3. 按同一笔尝试的标识核实下单、支付、发货、清空购物车的返回结果。标识不全就保留未知，不使用时间接近代替配对。这里的支付为模拟调用，实际业务还需核实独立的交易记录。
4. 核实确认页生成是否还依赖其他服务。重试不属于诊断动作。记录不全、超时或收到不可信页面时，不自动重发。

依据为 v0.10.3 的[结账服务执行顺序](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/checkoutservice/main.go#L228-L263)和[前端处理流程](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go#L349-L392)。程序在请求 PlaceOrder 之前会以 422 拒绝无效表单。探针只把这个已知分支排除在未确认提示外。更换版本或添加代理后需要复核这一假设。

## 复现

在仓库根目录使用[购物车实验准备的工具链和本地缓存](BUSINESS_FAULTS.md)。本实验只读哈希匹配的 v0.10.3 上游文件，需提供包含 src 的根目录。Go 模块和 NuGet 包必须已缓存。关闭模块下载并清空临时 NuGet 包源，构建文件在临时目录。

~~~powershell
python -m experiments.business.post_order --source C:/path/to/microservices-demo
python -m pytest tests/test_business_post_order.py tests/test_business_probe.py
~~~

运行真实 frontend、checkoutservice 和内存 cartservice。其他下游由本机回环 gRPC 服务模拟。程序在临时副本中为合成会话附加标记，只在指定结账阶段让选定接口返回 Unavailable，不改浏览器请求或 RPC 消息体。控制 60 秒后失效，测试时实际移除开关，并验证已过期的开关不会造成故障。

每次运行共十笔，包含基线、三个错误、三次恢复和三次过期验证。每笔只提交一次订单。验证同请求日志、按顺序记录的 RPC、模拟扣款、确认邮件和购物车。出错后只在相同会话追加一次 GET /cart。输出不含原始日志、会话编号、地址或支付字段。对照结果仅用于解释可观察边界，不与 V4 混合。

[探针的字段和触发条件](BUSINESS_PROBE.md) · [Prometheus 规则验证](PROMETHEUS_CHECKS.md)


## 支付调用返回错误，模拟入账仍可能完成

加上收据开关，再增加两种发生在同一个支付调用内的故障。整个实验从十笔扩展到十六笔，包含五次恢复和五次过期开关验证。不开启开关时保留原支付处理与输出，不创建收据文件。

~~~powershell
python -m experiments.business.post_order --source C:/path/to/microservices-demo --receipts
~~~

| 故障时点 | Charge 对外结果 | HTTP | 购物车行数 | 模拟收据事件 |
| --- | --- | ---: | ---: | --- |
| R01 收到调用，执行入账前返回错误 | Unavailable | 500 | 1 | received |
| R02 确认入账后，返回相同错误 | Unavailable | 500 | 1 | received、posted |

[本地夹具](../experiments/business/overlay/post_order_fixture.go)将 posted 事件追加到独立文件并同步到磁盘，作为**模拟交易生效的定义**。随后 R02 把成功响应换成与 R01 一致的错误。两次都只有一次支付调用。前端同一请求的事件类型、HTTP 状态、购物车和采集到的 RPC 序列完全相同。隐藏收据后，凭这些字段无法判断是否入账。无需也不允许通过重发订单确认。

[校验程序](../experiments/business/post_order.py)用每次请求前的文件位置和请求完成后的新记录核对收据。每笔都使用全新的合成会话，通过先前购物车记录分配的临时编号核实收据归属。支付和邮件 RPC 记录本身没有会话号，归属依据是串行、一次只有一笔请求的隔离采集窗口。重复、错配、缺失和错误顺序都会使本地实验失败。输出不含卡号、金额、会话、原始报错或用户信息。

这个实验用同一个模拟支付服务记账。只有完整覆盖该笔交易的收据窗口，才可以用未发现 posted 来排除入账。截断、乱序、多请求共用会话或者缺失交易标识时应保留未知。线上确认还需要交易系统实际提供的凭据。

[用这组实验做三次查询的盲测，定位错误和回退点](RECEIPT_REVIEW.md)
