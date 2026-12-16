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

## 从学习轨迹能定位到哪里

用[本地复核](TRAJECTORY_REVIEW.md)重放白名单 24 份学习记录。20 份最终报告可供复核，另外 4 份沿用弃权。3 份在已检查的前端页面中有 GET /cart 500，打开 `local/cart_rpc.md` 或[时间线](TRAJECTORY_TIMELINE.md#从购物车-500-查调用位置)查看。

| 调查 | 工具调用 | 首次可见轮次 | 本页 GET /cart 500 | 示例行号与证据 |
| --- | --- | --- | --- | --- |
| FL06-r1 | #6 | 4 | 8 笔 | 第 9、10 行。同页 8 笔都在 GetQuote 调用收到 Unimplemented |
| FL06-r1 | #42 | 18 | 4 笔 | 第 1 行完成记录。未配到错误行 |
| FL06-r2 | #8 | 6 | 8 笔 | 第 13、14 行。同页 8 笔都在 GetQuote 调用收到 Unimplemented |
| FL06-r2 | #25 | 15 | 3 笔 | 第 2 行完成记录。未配到错误行 |
| FL06-r2 | #28、#29 | 16 | 各 3 笔 | 两页都可见第 1 行完成记录。未配到错误行 |
| FL10-r3 | #45 | 26 | 9 笔 | 第 22 行完成记录。未配到错误行 |

每页按请求编号去重，跨页可能重叠。不同调查也可能对同一事件取证，表中数量不能直接加总。按固定版本前端流程，前两份调查已经可以追查报价调用及服务版本。不能仅凭返回码确认进入了配送服务方法。最后一份的九笔失败说明有查看购物车的请求失败，无法仅凭这页把它们归给配送、换汇或购物车服务，也不能据此认定它们导致其他请求变慢。

[核对程序](../triage/cart_rpc_review.py)复用[可见请求校验](../triage/visible_failures.py)，另要求原始回包和存档正文一致。按同一 Pod、请求、会话和方法路径核对，错误行须在完成行之前且时间落在这次请求内。跨页只用冲突否决关联，不能拼接两页凑出证据。每页每种结果取一处示例，行号从工具正文第一行开始，不含参数、回包头和页脚。页面未展示的内容不能补入。

这项判断以核对过的前端版本为前提，运行版本或日志格式不同时需重新验证。以上标注只存在本地，匿名包、结构修订授权、六份原有措辞草稿和原评分保持不变。

## 证据最早在哪一轮可用

[逐轮回放](TRAJECTORY_TIMELINE.md#在结果刚返回时看购物车错误)对整个调查只核对工具与轮次能否对上。每次判读仅接受同一次请求回显、工具名、返回编号和页脚能完整核对的前端日志。多容器合页、显式失败、冲突来源及无法确认展示范围的返回均不使用。单页内按请求排除冲突。逐轮与终局的调用定位都会拒绝含多个服务名的 Pod、正文夹入的来源声明和其他容器的行前缀。日志消息中提到另一个服务仍可核对。后续页不会改写当时的卡片，终局结论也不参与识别。

24 份学习记录共 475 轮。上表 7 页在逐轮检查中的行号和分组不变。另有 FL06-r3 的第 10 次调用在第 6 轮可见，200 行中 38 笔 GET /cart 500 都配到 GetQuote 调用收到 Unimplemented。示例是正文第 1、2 行，另有 2277 行未展示。该份最终结构化结论后仍有正文，终局入口弃权，保留原评分。

| 调查 | 首次看到 GetQuote 错误 | 首次发出 shippingservice 日志请求 |
| --- | --- | --- |
| FL06-r1 | 第 4 轮 #6 | 第 7 轮 #13 |
| FL06-r2 | 第 6 轮 #8 | 第 7 轮 #11 |
| FL06-r3 | 第 6 轮 #10 | 第 6 轮 #11 |

日志请求的先后只说明时间上能否利用该提示。Agent 可能已经通过资源查询在核对目标。首个日志请求也不能证明检查过报价方法入口。原调查没有使用这些新增提示，因此不能据此计算节省的轮次或正确率提升。

## 复跑

使用[固定的本地源文件](../experiments/business/upstream.json)、兼容的 Go 工具链和已缓存的 Go 模块。实验关闭模块下载和上游启动时的元数据查询。输出选择新文件，只保留固定类别、状态和计数。单元测试不需要 Go 或上游代码。

~~~powershell
python -m experiments.business.cart_quote --source $BoutiqueSource --repeats 3 --out .\cart-quote.json
python -m pytest -q tests/test_cart_quote.py tests/test_cart_rpc_review.py tests/test_cart_rpc_rejection.py
python -m pytest -q tests/test_cart_reply_replay.py tests/test_cart_reply_guards.py tests/test_cart_reply_origin.py
python -I -S scripts/turn_replay_repro.py --out .\visible-turns.json
~~~
