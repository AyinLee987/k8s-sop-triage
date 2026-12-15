# 加购 500 后，下单 200 买到了什么

本地重放同一个下单任务，目标是新增两件 A。压测记录都显示加购 500、下单 200，结果可能有三种。订单中有两件 A、只有旧商品 B，或者一件都没有却收了运费。前端两次响应都相同的情况下，仍能出现这三种结果。

**排障时先查三件事**。哪个请求报错，加购写入有没有成功，实际订单有哪些商品。任何一项缺少证据就单独保留未知。下单已返回时不要靠重试加购或结账来确认。

## 同一个报错有几种含义

固定使用 Online Boutique v0.10.3 的[负载任务](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/loadgenerator/locustfile.py#L45-L69)。checkout 先调用 addToCart，再提交订单。前端[加购成功后返回重定向](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go#L211-L238)。在实测版本中，Locust 把跳转后的结果记在最初的 POST 上。

每次用新会话。商品 A 与 B 在本实验中单价都为 5.17 美元，固定运费 2 美元。B 是专门在任务前加入并读回的旧商品。支付、运费和发信依赖均由本地程序模拟。用订单确认消息中实际出现的商品及件数，核对模拟支付入参和结束后的购物车。

| 购物车故障 | 前端加购 POST | 跳转 GET | 客户端记作加购 | 下单 POST | 订单内容 | 模拟扣款（美元） |
|---|---:|---:|---:|---:|---|---:|
| 无故障 | 302 | 200 | 200 | 200 | A × 2 | 12.34 |
| 写入前失败 | 500 | 未发起 | 500 | 200 | 空 | 2.00 |
| 已有 B，写入 A 前失败 | 500 | 未发起 | 500 | 200 | B × 1 | 7.17 |
| 写入成功后返回错误 | 500 | 未发起 | 500 | 200 | A × 2 | 12.34 |
| 写入成功，首次读取失败 | 302 | 500 | 500 | 200 | A × 2 | 12.34 |

仅执行 addToCart 的对照中，首次读取失败后没有下单，购物车还留有 A × 2。单凭购物车错误不能推断该会话一定会提交订单。

## 拦截放在哪里

两项干预分开验证。客户端修改只在内存中生效。服务端修改只存在于临时构建的[结账服务](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/checkoutservice/main.go#L213-L254)。服务端在读取购物车后、准备商品前拒绝空列表，此时前端下单返回 500。保护实验没有改变现有集群。

| 情况 | 客户端看到加购失败就停止提交 | 只在服务端拒绝空购物车 |
|---|---|---|
| 写入前失败，购物车原为空 | 未提交，无扣款，购物车为空 | 拒绝，未调用支付 |
| 写入前失败，已有 B | 未提交，无扣款，保留 B × 1 | 结算了 B × 1 |
| 写入成功后返回错误 | 未提交，无扣款，保留 A × 2 | 结算了 A × 2 |
| 跳转读取失败 | 未提交，无扣款，保留 A × 2 | 结算了 A × 2 |
| 正常或读取慢但成功 | 结算了 A × 2 | 结算了 A × 2 |

先停止提交能挡住上述错单，同时可能留下已经写入的商品。不要直接重发整套流程。真实业务恢复前还要确认购买意图、同会话最新商品和并发变更，服务端需要独立校验。实验没有测量真实用户购买意图或实现生产支付防重。

## 只看下单接口会漏掉什么

让首次读取额外等待 220 毫秒。第二次独立运行中，原任务 4 次的客户端耗时中位数分别为加购 227.029 毫秒、下单 2.930 毫秒、完整任务 239.214 毫秒。计时包含浏览商品、加购、跳转和结账，排除建连前的进程启动与事后核对。每一列独立取中位数。耗时仅用于展示计量范围，不当成生产阈值。

建议保留下单接口的原延迟指标，单列完整任务的成功率和耗时、结果不符次数、已中止次数与未确认次数。任务成功必须核对预期商品与结算商品。没有订单证据就记未确认。避免把会话和订单编号作为监控标签。性能压测中可以记录失败后继续提交的独立对照组，不能将其混入正常购买成功率。

## 复现

先按[业务故障实验](BUSINESS_FAULTS.md)准备同一上游版本及 Go、.NET 9 的本地依赖缓存。源码目录保留原始 LF 字节，还需要 src/loadgenerator 下的 locustfile.py 和 [requirements.txt](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/loadgenerator/requirements.txt)。单独的 Python 3.12 环境执行任务。以下为 Windows 上已验证的准备方式，安装依赖需要软件源或本地 wheel 缓存。

~~~powershell
$source = "C:\path\to\microservices-demo"
$envPath = Join-Path $env:TEMP "boutique-locust"
py -3.12 -m venv $envPath
$client = Join-Path $envPath "Scripts\python.exe"
& $client -I -m pip install --only-binary=:all: -r "$source\src\loadgenerator\requirements.txt" pywin32==310 setuptools==78.1.1 colorama==0.4.6
& $client -I -m pip check
python -B -m experiments.business.journey --source $source --client-python $client --repeats 4 --out "$env:TEMP\journey.json"
~~~

- [运行器](../experiments/business/journey.py)只接受本地源码，校验版本摘要，关闭构建时的依赖下载。每个服务只监听本机回环临时端口。任务执行时不需访问集群、模型或远程支付。输出路径需是新文件。
- [独立进程](../experiments/business/overlay/journey_client.py)校验任务文件、依赖清单及其中 29 个包版本。实测 Windows Python 3.12.10、Locust 2.33.2。上游锁定的 ConfigArgParse 1.7 在 Windows 安装时有撤回警告。本机安装后 pip check 通过。应用源码摘要和包版本检查不能替代依赖文件的供应链校验。
- [故障注入](../experiments/business/overlay/journey_gate.go)只接受特定合成会话与 60 秒内的本地开关。只触发一次。实验调用真实的 Go 前端、Go 结账服务和 .NET 购物车服务。依赖采用内存缓存与本地替身。无真实 Redis、流量调度或并行用户。每一笔串行隔离，无法用这个方法直接归并生产中的并发订单。
- 19 个组合各 4 次，轮次间反转执行顺序。每个构建另有首尾两次正常校验，不计入 76 次。第二轮产物 checkout-journey-v2 增加了购物车服务成功记录，lines 为不同商品行数。每一轮核对客户端事件、按请求配对的前端日志、故障位置、购物车读写顺序、订单明细、清空和余量。两轮剔除耗时和新增字段后逐项相同。
- 结果文件含注入位置及策略，供出题者使用。不得整份交给被测诊断程序。默认单测 `python -m pytest tests/test_journey.py` 不需要 Locust 或构建工具。完整运行还会执行 [Go 测试](../experiments/business/overlay/journey_gate_test.go)。

下单返回 500 时如何查是否已经入账，见[下单后的故障](POST_ORDER.md)。
