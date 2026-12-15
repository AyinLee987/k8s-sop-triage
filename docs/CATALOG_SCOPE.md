# 把推荐等待时间归到正确的调用方

遇到“推荐阶段查询了五件商品”，先分清谁调用了哪个接口。下图列出 Online Boutique v0.10.3 一次商品详情请求中的部分路径，省略货币、购物车等其他调用。

~~~text
frontend  →  productcatalogservice.GetProduct       当前商品
frontend  →  recommendationservice.ListRecommendations
             └→ productcatalogservice.ListProducts  推荐服务查一次商品列表
frontend  ←  推荐编号
frontend  →  productcatalogservice.GetProduct       按编号依次查详情，遇错停止
frontend     查询全部成功后，最多保留四件
~~~

[推荐服务](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/recommendationservice/recommendation_server.py#L61-L77)查列表、筛选并返回最多五个编号。[前端](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/rpc.go#L99-L117)逐个取详情，最后才截取展示项。[商品页](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go#L154-L186)还会先查询当前商品。

五个推荐编号全部取回时，推荐链路有五次 GetProduct，商品详情请求合计六次 GetProduct，另有一次 ListProducts。不能用展示四件反推出调用了四次，也不能把整个区间的耗时都分配给推荐服务。

## 在本地复核历史结论

按[轨迹复核说明](TRAJECTORY_REVIEW.md)运行。只在命中明确调用方表述、可见的镜像标签、对应 Pod 和实际返回的推荐列表时给出条件式建议。汇总在 `local/catalog.md`，逐条数据在 `local/<票号>/catalog.json`。不输出商品编号，不将事后查阅的源码放入匿名复核包，不更改原答案和评分。

FL04-r2 给出了具体例子。

| 首次可见轮次 | 来源 | 能确认的范围 |
|---:|---|---|
| 3 | #4 的 Pod 表 | 镜像标签对应 v0.10.3，不能单凭标签验证实际二进制 |
| 8 | #13 的推荐页 | 返回 40 行，每行有五个商品编号 |
| 15 | #26 的推荐页 | 返回 11 行，每行也有五个编号。两页不能简单相加 |
| 19 | 最终报告 unexplained.0 | 将五次 GetProduct 的调用方写成了推荐服务，仍承认无法拆分耗时 |

第 8 轮具备对照版本和列表的条件。源码核验发生在事后，不能据此把第 8 轮判作错误步骤。保留“经推荐路径发生多次查询”的解释，校正调用方，进一步核对 not_causes.0 的时长归属。仍需同请求的 RPC 记录来确认实际成功次数和业务耗时。仅覆盖有限措辞，不能拿参与开发的这条记录估计独立纠错成功率。

另有旧实验库 [xinc-B 的 E2](../holmes/skills/xinc-B/boutique-productcatalogservice/SKILL.md) 将推荐链路写成五次 ListProducts。保留原库以便复现。该次调查没有读过这条经验，不能把这个错误归因于该库。

## 复验前端调用次序

需已缓存 Go 模块和锁定的上游文件。命令仅复制并校验 frontend 的源码，在临时目录关闭云元数据探测，保留原 rpc.go。通过内存 gRPC 返回可控数量的推荐编号并观测实际调用，不运行集群或模型。

~~~powershell
python -m experiments.business.catalog_path --source C:/path/to/microservices-demo
python -m pytest tests/test_catalog_scope.py tests/test_log_query_guard.py
~~~

| 模拟返回编号数 | 失败位置 | 实际 GetProduct 次数 | 函数返回商品数 |
|---:|---|---:|---:|
| 0、1、4、5、6 | 无 | 0、1、4、5、6 | 0、1、4、4、4 |
| 6 | 第 3 次 | 3 | 0 |
| 6 | 第 5 次 | 5 | 0 |

六个编号用于额外检查前端边界，不代表锁定的推荐服务会产生六件。七组都只向推荐服务请求一次，非空组观察到的最大并发处理数为一。测试没有渲染页面。推荐出错可导致推荐项为空，不能直接推断整页失败。

## 后续对照

新增的[可选 Holmes 说明](../holmes/skills/rpc-scope-v1/boutique-rpc-scope-v1/SKILL.md)提示按调用方、方法和阶段核实证据。基础组沿用 `--skills holmes/skills/svc-sop-v0-metrics`，处理组单独采用 `--skills holmes/skills/svc-sop-v0-metrics,holmes/skills/rpc-scope-v1`。原来的日志查询实验保持独立。尚未验证真实模型是否读取或采用了这份说明。

## 单个商品作为输入，为什么日志里有五个编号

固定版本的[商品页](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go#L144-L186)查询推荐时只传入当前商品编号。[推荐服务的日志](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/recommendationservice/recommendation_server.py#L61-L77)里虽然写着 Recv，打印的却是挑选出的返回列表。打印发生在构造响应之前，不能保证前端收到了这些编号。

下列两个本地实验可以单独复验。第一个要有上面离线缓存的 Go 依赖。第二个只需 Python 标准库和固定版本的 `src/recommendationservice/recommendation_server.py` 原始文件。后者单独核对 SHA-256，只运行 ListRecommendations 方法，其他模块和服务均用内存替身。原有业务实验所需的源文件清单保持不变。

~~~powershell
python -m experiments.business.catalog_path --source C:/path/to/microservices-demo --product-route
python -m experiments.business.recommendation_log --source C:/path/to/microservices-demo
python -m pytest tests/test_product_route.py
~~~

**一个输入，多个结果。** 使用原前端处理函数、中间件、模板和内存 RPC。用客户端上下文核对每次 RPC 的请求标识与会话，再核对响应正文、链接数量及顺序。购物车中另有一种商品，未混入推荐参数。下表的商品查询次数包括当前商品和触发失败的那一次。

| 干预 | HTTP 状态 | 推荐请求 | 商品查询 | 实际展示推荐数 |
| --- | ---: | ---: | ---: | ---: |
| 返回空列表 | 200 | 1 | 1 | 0 |
| 返回 1 个编号 | 200 | 1 | 2 | 1 |
| 返回 5 个编号 | 200 | 1 | 6 | 4 |
| 推荐 RPC 失败 | 200 | 1 | 1 | 0 |
| 第 3 个推荐详情失败 | 200 | 1 | 4 | 0 |
| 第 5 个推荐详情失败 | 200 | 1 | 6 | 0 |
| 当前商品查询失败 | 500 | 0 | 1 | 0 |

第 5 项本来不会展示，但取它失败会让前 4 项也消失。这个故障和 5 项全部成功时，入口状态、推荐请求数、商品查询数三项读数完全一样。前端会写警告。诊断时可进一步检查推荐区的实际内容和对应请求的警告。实验只替换下游响应，未连接真实后端。三遍实验的汇总相同。

**同一行日志，多个输入。** 用 9 种商品，在 10 个请求里分别传入 0 到 9 个不同的在售编号。为了观察是否存在相同的返回结果，在每个可选集合内按编号顺序取前 5 个，数量不足时取全部。对照改变了抽样选择，原方法的排除逻辑、记录位置与返回值保持不变。

- 排除 0 至 4 个靠后的编号时，返回的 5 个编号完全相同，整条日志消息也相同。
- 排除 5 至 9 个时，依次返回 4、3、2、1、0 个编号。只有一个返回编号时，实际传入了 8 个。
- 这个构造证明存在无法仅凭返回列表区分的请求。不能用它估算生产流量比例，也不能从单条消息还原具体来源页面。
