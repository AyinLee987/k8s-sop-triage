# 换汇有追踪标识，为什么还对不上订单

在仓库锁定的 Online Boutique v0.10.3 中，`checkoutservice` 的 `convertCurrency` 接收订单上下文，调用换汇客户端时却换成了 `context.TODO()`。一笔单商品订单会触发两次换汇，先换商品价格，再换运费。第二次调用正是[支付前间隔](TRAJECTORY_DRAFT.md#清单和支付查询是同一时段吗)的候选起点之一。即使服务端都记录了有效追踪标识，这两段也可能不属于下单的追踪链。

## 原版和一行改动的对照

[实验脚本](../experiments/business/checkout_context.py)按 [SHA-256 清单](../experiments/business/upstream.json)在两个临时目录分别准备 checkoutservice。原版不改。另一份仅将 `pb.NewCurrencyServiceClient(cs.currencySvcConn).Convert(context.TODO(), …)` 的首个参数换成传入的 `ctx`。未改动上游缓存、已部署服务或历史基准。

[Go 测试](../experiments/business/overlay/checkout_context_test.go)直接调用真实的 `PlaceOrder` 方法。六个依赖用进程内 gRPC 模拟，商品 5 美元，运费 2 美元，无卡数据。每笔订单带有本地创建的采样追踪和 10 秒截止时间。使用该版本的 OpenTelemetry 客户端和服务端拦截器。接收端逐次核对追踪标识是否等于本笔订单的标识，并检查是否收到截止时间。没有导出链路、订单标识或地址。

| 每轮 8 个单商品订单 | 原版 | 传入订单上下文 |
| --- | ---: | ---: |
| 成功且订单结果符合检查 | 8 | 8 |
| 接收端调用数 | 72 | 72 |
| 有有效追踪标识 | 72 | 72 |
| 与订单共用追踪标识 | 56 | 72 |
| 换汇调用与订单共用追踪标识 | 0 / 16 | 16 / 16 |
| 接收端可见截止时间 | 56 | 72 |
| 每笔订单涉及的追踪条数 | 3 | 1 |

原版每笔第 3 和第 5 次依赖调用均为换汇，恰好也是失去订单追踪和截止时间的两次。报价与支付仍沿用原来的追踪。反过来先运行修订版、再跑原版，结果一致。这个对照确认本地版本的传播缺口。不能假定历史调查中的部署、采样和时钟与这里相同，也没有测得故障耗时因而下降。

**给排障复核者的建议**是先查同一笔订单的换汇和支付能否通过追踪标识关联。单看“每条记录都有 ID”会漏掉断开的调用。如果换汇不在这条追踪里，应先确认部署版本和上下文传播，保留关联不明的结论。即使同一条追踪中也有两次换汇，仍需通过调用位置或父子关系区分商品与运费。

## 离线复核

准备原始 LF 字节的本地 v0.10.3 源码、兼容的 Go 工具链及已填充的模块缓存。从仓库根目录运行以下命令。脚本禁用代理、模块下载与自动工具链切换，测试用 `bufconn`，不监听网络端口。普通 [Python 测试](../tests/test_checkout_context.py)不启动 Go。

~~~powershell
python -B -m experiments.business.checkout_context --source <本地源码根目录>
python -B -m pytest -q tests/test_checkout_context.py
~~~
