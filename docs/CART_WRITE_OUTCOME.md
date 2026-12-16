# 两次加购都报同样的错，哪一次写了购物车

[进程内 gRPC 实验](CART_CHALLENGES.md)在方法与调用方之间制造了不同结果。再往下一层，实际执行 Online Boutique v0.10.3 的 [RedisCartStore.AddItemAsync](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/cartservice/src/cartstore/RedisCartStore.cs#L26-L99)。这里核对它调用的缓存是否已经替换字节。使用可控的内存缓存，未连接真实 Redis，没有启动 HTTP 或 gRPC 服务器。下表状态来自原版方法抛出的 RpcException。

## 单次操作

同一商品原来有 2 件，本次加 2 件。每一行都重新初始化。两处写失败共用同样的异常。程序核对两次外层状态码及非空的错误详情完全相同，错误详情不落盘。

| 缓存动作 | 方法状态 | 发起写入 | 替换缓存值 | 原版方法回读 | 副本上再加 2 件 |
| --- | --- | --- | --- | --- | --- |
| 读取失败 | FailedPrecondition | 0 | 0 | 2 | 4 |
| 替换前报错 | FailedPrecondition | 1 | 0 | 2 | 4 |
| 替换后报错 | FailedPrecondition | 1 | 1 | 4 | 6 |
| 正常返回 | OK | 1 | 1 | 4 | 6 |

把调用返回的错误码、错误详情、读写尝试次数都看完，仍然分不开两次写失败。每次先独立解码缓存里的 protobuf，再用新的 RedisCartStore 读回核对。最后一列只在复制的字节上模拟一次正常加购，核对原缓存没有改变。由此可见，直接重试可能多加两件。

## 并发时连回读也不够

两个调用读同一个初值 2，都想写回 4。两个 SetAsync 均挂起后，先放行其中一个，确认它返回错误、另一个还在等待，再放行另一个。每次只有一个把新值写进缓存，两者返回的异常状态和详情相同。独立切换放行顺序和写入者，得到四种条件。

| 先完成 | 两个返回码 | 初值与回读 | 写入尝试与实际提交总数 | 目标调用是否提交 |
| --- | --- | --- | --- | --- |
| 目标调用 | 同为 FailedPrecondition | 2 → 4 | 2 次尝试、1 次提交 | 否 |
| 目标调用 | 同为 FailedPrecondition | 2 → 4 | 2 次尝试、1 次提交 | 是 |
| 另一个调用 | 同为 FailedPrecondition | 2 → 4 | 2 次尝试、1 次提交 | 否 |
| 另一个调用 | 同为 FailedPrecondition | 2 → 4 | 2 次尝试、1 次提交 | 是 |

每两行形成一对。隐藏各自的提交次数后，公开记录逐项相同，目标调用的结果却相反。只拿到这些证据，复核器可以确认净增 2 件，不能确认是哪次调用写入。只有补回匹配到这次调用的提交记录，才给出针对这次操作的判断。输出文件包含实验答案，仅适用于回看。

[复核器](../triage/cart_write_review.py)只适用于已确认覆盖完整、相同缓存键、所有调用读取相同快照、写回相同正增量、每次最多替换一次且没有其他写入者的场景。若总提交数已知，可以排除不符合它的归属方式。覆盖不明时先核对范围，总数与回读矛盾时核对快照。已提交只说明一次替换实际发生，最终保留时长、持久性和支付状态需要其他证据。

这些限制也适用于排障报告。看到 [FL03-r1 的入口记录](CART_DELAY.md)不能确认加购完成或耗时。本实验未证明历史事故曾出现写入后异常。与[加购和下单交错](CART_RACE.md)相比，这里没有清空或付款，两次加购都返回错误。

## 离线验证

需要 Python 3.11+、.NET 9 SDK、已缓存的 NuGet 包及[锁定源文件](../experiments/business/upstream.json)。源码目录包含 src，保持原始字节。使用新输出文件。

~~~powershell
python -B -S -m experiments.business.cart_write_outcome --source C:\path\to\microservices-demo --repeats 3 --out cache-results.json
python -m pytest tests/test_cart_write_outcome.py tests/test_cart_write_review.py
~~~

[运行器](../experiments/business/cart_write_outcome.py)只在临时副本中用[实验入口](../experiments/business/overlay/CartWriteOutcome.cs)替换 Program.cs，清空 NuGet 下载源。三次独立构建得到相同结果。单元测试用手写数据核对协议，另行穷举 1 至 5 个并发调用下的 62 种提交分配，检查 300 组可见证据下的归属边界。
