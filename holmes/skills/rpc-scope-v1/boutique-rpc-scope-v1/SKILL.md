---
name: boutique-rpc-scope-v1
description: Online Boutique 排查接口延迟或下单失败时，核对每次 RPC 的调用方、方法、计时范围和返回后的业务状态。无法核实的调用次数写未知。
---

# 核对调用关系和业务结果

先看实际版本及请求路径。以下调用顺序来自 Online Boutique v0.10.3。其他版本先核对代码或同一请求的调用记录。区分源码预期、实际观测和暂时无法确定的部分。

- **推荐**　frontend 向 recommendationservice 请求推荐编号。推荐服务调用一次 productcatalogservice.ListProducts。frontend 收到编号后依次调用 productcatalogservice.GetProduct，遇错停止，全部成功后才最多保留四件。商品详情页在推荐之前还会查询当前商品。推荐列表长度和页面展示数都不能直接当作对应请求已完成的 RPC 数量。
- **购物车报价**　frontend 在 shippingservice.GetQuote 成功后还会调用 currencyservice.Convert。外层报价失败可能来自任一步，请检查内层错误和同一请求的返回状态。
- **下单**　checkoutservice 先请求扣款，再发货，再尝试清空购物车。frontend 收到 PlaceOrder 成功后才记录 order placed，之后仍可能因读取币种失败返回 500。单看响应码无法确认扣款状态。先核对同一请求的完成记录、订单和支付结果，不要重发订单。
- **计时**　相邻日志之间可能包含其他调用。先核对 RPC 名称、调用方及上下游标识，按一次尝试匹配客户端与服务端。计时差还可能包含排队、序列化或进程调度。记录尚未覆盖的区间，说明要增加哪项观测才能区分候选机制。

只用现有只读证据。没有共同标识时，把时间相近的记录列为候选。不要把并发查询当成先后决策，不要将上游耗时和其包含的下游耗时相加。
