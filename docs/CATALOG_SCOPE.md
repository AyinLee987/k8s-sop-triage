# 把推荐等待时间归到正确的调用方

若商品页仍然返回 200，但推荐内容消失或重复，见[商品页探针与同请求复核](PRODUCT_PROBE.md)。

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

## 同样等了一秒，原因能分清吗

在锁定的前端源码副本上运行商品页、中间件和模板。用内存 gRPC 替代下游，在推荐列表选好后打一个模拟标记。客户端分别记录收到列表回复和最后一笔推荐详情回复的时刻。请求结束取原中间件的完成日志。用 Go 的虚拟时钟单独给三处加入等待，正常逻辑的计算和传输不占虚拟时间。

| 人为加入的等待 | 列表标记到收到列表 | 收到列表到最后一笔详情 | 最后一笔详情到页面完成 | 请求总耗时 |
| --- | ---: | ---: | ---: | ---: |
| 无 | 0 | 0 | 0 | 0 |
| 下游返回推荐列表前 | 1000 | 0 | 0 | 1000 |
| 五笔详情各等 200 毫秒 | 0 | 1000 | 0 | 1000 |
| 模板第一次写入响应时 | 0 | 0 | 1000 | 1000 |

单位为虚拟毫秒。四组均返回 200，展示四件商品，连同当前商品共发出六次 GetProduct。三组慢请求在选好列表后都还要等一秒。只知道何时收到列表，后两组仍相同。只知道何时收到最后一笔详情，前两组仍相同。在这三个对照中，合看两处时点就能确定等待落在哪一段。

实际记录中应先核对请求身份、RPC 是否成功以及详情是否提前停止。即使找到了耗时区间，其中仍可能包含传输、调度、其他调用或渲染。区间边界不能直接识别责任服务。虚拟时钟只用来构造可重复的反例，无法衡量集群的实际延迟。

复现需要 Go 1.25 或更高版本，本机已有锁定源码和前端模块缓存。程序核对源码 SHA-256，在临时副本中关闭启动时的云元数据查询，禁用 Go 代理与工具链下载。测试只导出状态、数量和时长。

~~~powershell
python -m experiments.business.recommendation_wait --source C:/path/to/microservices-demo
python -m pytest tests/test_recommendation_wait.py
~~~

## 从两页真实记录检验一种解释

若要检查所有可配方案中，至少几笔商品请求在打印列表后还要等 900 毫秒，见[两份排查的等待下界](RECOMMENDATION_DELAY.md)。

FL04-r3 的第 18 轮第 36 行以单个商品编号的记录少为由，判断商品详情页基本不查推荐。这个判断会低估一段可能有多次查询的路径，值得复核报告中排除推荐服务的 `not_causes.4`。不能由此直接推断前端限流的影响或把推荐服务改判为根因。

1. 第 3 轮可见 #3 的镜像标签。第 4 轮可见 #6，前端只显示 200 行，省略 5,287 行。按请求标识、会话、路径、商品编号和时间核对出 23 笔完整的 HTTP 200 商品请求。另有 3 笔缺完成行。
2. 第 5 轮可见 #8，推荐日志只显示 40 行，省略 465 行。36 行返回五个编号，4 行返回三个，没有单编号行。两页没有可核对的共同标识。这里测试最早一对可举出反例的页面，不将它们当作报告所称的同一个 20 秒窗口。
3. 只取开始和结束时间均落在推荐页首末记录之间的商品请求。在进入商品页处理函数至请求完成之间，若列表记录输入，须恰为当前商品一项。若列表记录返回，则当前商品须被排除。每条日志最多分配一次。
4. 增加约束时，让同样范围内的 11 笔购物车浏览和 1 笔下单成功也各占一条记录。购物车商品未知，只检查进入购物车处理函数到请求完成的时间。下单用订单生成后到请求完成的时段，因为[下单成功页查询推荐时没有传商品](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/frontend/handlers.go)。若商品目录保持不变，下单的返回项数还须达到可见列表中不同商品总数与 5 的较小值。

| 只平移推荐时钟 | 区间内商品页 | 按输入最多可配 | 按返回最多可配 | 14 笔完整配法 | 26 笔联合配法 |
| --- | ---: | ---: | ---: | ---: | ---: |
| −100 毫秒 | 14 | 0 | 14 | 448 | 12 |
| 保持原值 | 14 | 0 | 14 | 224 | 32 |
| +100 毫秒 | 14 | 0 | 14 | 160 | 48 |

这些完整配法要求每笔纳入的请求均有一条不同的相容日志，不强求使用所有日志。对照中的三个时钟偏移只是敏感性检查。未估计真实时钟误差，也没有按配法数估算概率。查询经过筛选和截断，因此不能凭零匹配排除一次调用。有相容配法说明即便每个商品页都调用了推荐，仍可得到这样的记录。

程序按页分析，保留工作量上限。超过 96 笔完整请求、256 条推荐记录或 128 组候选页时不做相应推演。先用增广路求最多能配到多少笔，再逐笔计数，合并后续可用日志相同的状态。单次推演超过十万次候选尝试就停止计数，不把未算完显示为零。只发布能构造完整商品页配对反例的案例，因此不能拿该页面估算全体请求匹配率。穷举测试独立核对了全部 512 种三对三关系。

~~~powershell
python -m pytest tests/test_catalog_scope.py tests/test_recommendation_match.py tests/test_product_route_review.py
~~~

## 在报告生成前能看见哪些证据

`triage.catalog_coach.context(messages)` 只接收一次对话截至本批回包的消息，保留全局调用号。新问题、指令或已完成的上一份答复会隔开两次调查。只用已回齐、能核实工具名、参数和回包来源的批次。提示不包含请求标识、商品编号、原文或实际 Pod 名。

- 两个 Pod 必须同时出现在一张未筛选的直接镜像表里。另一次直接读取即使只有一个服务、改了列名或调换了顺序，若显示副本或版本冲突，也要撤回提示。镜像标签仅支持有条件的源码解释。
- 先查推荐服务的列表回包。另有可核实的商品页时，才检查上述时间配对反例。最多比较 32 对页面。以不平移时能给出完整配法为条件，不能推断时钟同步或认定一次实际调用。
- `python scripts/catalog_coach_audit.py` 逐批检查 24 份学习记录，在冻结各次判断之后核对原评快照。475 次决策中有 451 批工具回包。两份同题调查各有 3 个被引用的调用，均能与归档回执核对。两组证据分别比最终答复早 11、13 轮可见。含最终答复在内，两份调查共 26 个决策点有证据。这是证据持续可见的次数，不适合重复发出 26 条提醒。
- 回放没有发送请求。只能用来测量何时有条件提出核对，无法判断模型会不会采纳，或原评分会不会改变。
