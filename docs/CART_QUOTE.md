# GET /cart 返回 500，能定位到哪次调用

“获取运费报价失败”可能是报价 RPC 出错，也可能是**报价已成功，接着把运费换算到当前币种时出错**。查看最外层报错会混淆这两种情况。反过来，直接搜索“换汇失败”也会误读远端附带的错误描述。

## 先看前端在哪一步返回

固定版本的[查看购物车处理器](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go#L251-L303)先取币种、购物车和推荐，再取运费。空购物车也进入[运费报价和换汇](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/rpc.go#L77-L97)。前端对推荐失败只记警告，后面的请求仍可能成功。这里只讨论该版本的 GET 请求。[加购 POST](CART_BOUNDARY.md) 和 [POST 后的跳转](LOCUST_CART.md)要分别核对。

[识别程序](../triage/cart_quote.py)只在已核对同一笔 GET /cart 请求的错误和 500 完成记录后使用。取第一个 `rpc error: ` 前完整的前端包装，检查紧随的标准错误码。下表用短语代指精确匹配的包装层。

| 前端看到的顺序 | 定位到的调用 | 仍需核对 |
| --- | --- | --- |
| 读取购物车失败 → RPC 错误 | cartservice.GetCart | 本次处理是否在到达报价前结束 |
| 获取报价失败 → RPC 错误 | shippingservice.GetQuote | RPC 实际送到哪里，服务端有无进入业务方法 |
| 获取报价失败 → 运费换汇失败 → RPC 错误 | currencyservice.Convert | 该次换汇前返回的报价、目标币种和 RPC 结果 |
| 获取报价失败 → RPC 错误 → 描述中提到运费换汇 | shippingservice.GetQuote | 远端错误描述不能证明前端发起了换汇 |
| 只有 500、只看到最外层、缺少可信回包或包装形式未知 | 保留未定 | 同请求的前端错误记录与调用顺序 |

## 在实际前端上核对

[实验](../experiments/business/cart_quote.py)在临时源码副本上运行原前端处理器和日志中间件。[Go 对照](../experiments/business/overlay/cart_quote_test.go)用内存 gRPC 服务模拟下游。固定请求为查看空购物车，当前币种为 USD，报价为 2 美元。核对请求编号、顺序、响应及警告，另用客户端拦截器记录实际 RPC，在服务端分别计数到达拦截器和进入报价方法的次数。

| 合成条件 | HTTP | 客户端最后一次调用 | 进入报价业务方法 |
| --- | --- | --- | --- |
| 全部成功 | 200 | Convert 成功 | 是 |
| 仅取推荐失败 | 200，另有警告 | Convert 成功 | 是 |
| 购物车读取失败 | 500 | GetCart · Unavailable | 否 |
| 获取报价失败 | 500 | GetQuote · Unavailable | 是 |
| 取得报价后换汇失败 | 500 | Convert · Unavailable | 是 |
| 报价错误描述内含换汇报错 | 500 | GetQuote · Unavailable | 是 |
| 进入报价方法前返回错误 | 500 | GetQuote · Unimplemented | 否 |
| 进入报价方法后返回相同错误 | 500 | GetQuote · Unimplemented | 是 |

末两组 HTTP 状态、前端错误全文、告警和客户端 RPC 顺序及状态完全相同。此时能定位到前端哪次调用返回错误，不能凭此证明业务代码有没有执行。下一步应按同一次 RPC 查服务端入口与方法记录，另核对目标地址和服务版本。实验没有模拟真实集群的路由或延迟，不推断任何历史故障的原因。

## 复跑

使用[固定的本地源文件](../experiments/business/upstream.json)、兼容的 Go 工具链和已缓存的 Go 模块。实验关闭模块下载和上游启动时的元数据查询。输出选择新文件，只保留固定类别、状态和计数。单元测试不需要 Go 或上游代码。

~~~powershell
python -m experiments.business.cart_quote --source $BoutiqueSource --repeats 3 --out .\cart-quote.json
python -m pytest -q tests/test_cart_quote.py
~~~
