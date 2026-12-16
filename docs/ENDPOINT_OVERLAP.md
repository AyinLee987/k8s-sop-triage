# 配送与支付出现同一就绪端点，能确认什么

FL06 的三次调查都出现相同现象。在同一页 EndpointSlice 结果中，配送和支付两个 Service 各有一个明确标为就绪的端点，目标引用名和地址完全相同。这比只查 [Service 选择器](SERVICE_PROJECTION.md) 多了一项实际观测。第二遍还看到两边所属切片的端口名、协议和端口号一致。

**这能支持检查转发目标是否配置错误。** 查询只取到目标引用名，缺少类型、命名空间和 UID 等信息。即使地址相同，也没有把某次 GetQuote 的请求与具体 Pod 或业务方法关联起来。需要另查该次请求的[实际接收端与方法记录](CART_QUOTE.md#收到-unknown-service-能证明请求去了支付服务吗)。

## 按证据到达的顺序读

| 调查 | 配送选择器指向支付应用 | 两个服务的选择器是否都查到 | 共同就绪端点在哪一轮可见 | 当时能否核对端口 |
| --- | --- | --- | --- | --- |
| FL06 第一遍 | #7，第 5 轮 | 这页只查到配送一侧 | #8，第 5 轮 | 未查切片端口 |
| FL06 第二遍 | #9，第 7 轮 | 两个都选择支付应用 | #10，第 7 轮 | 两边切片均有相同的端口三元组 |
| FL06 第三遍 | #12，第 7 轮，#13 第 8 轮复查 | 前页只有配送，后页有两侧，选择相同 | #16，第 9 轮 | 从端点内取端口得到空值 |

前两遍的选择器与切片结果在同一轮才可见，不能说模型看了选择器才决定查切片。第三遍发出 #16 之前已能看到两页配置证据。所有结论只限返回内容，不能把不同时间查到的配置等同于同一时刻的集群快照。

24 条 FL 学习记录中，有 21 次非空查询，8 次能检查同页共享，涵盖 79 条切片记录和 79 条明确就绪的成员记录。另 13 次未满足字段与表达式限制，没有据此排除共享。7 页出现了 `frontend` 与 `frontend-external` 的共享，两者在固定清单中本来就选择同一个应用。这 7 页中又有上述 3 页出现了清单预期选择不同应用的配送与支付。切勿把各页当作独立故障或统计为十起错误。

## 对照逻辑

[字段检查器](../triage/endpoint_overlap.py)只接收 boutique 命名空间中 discovery.k8s.io/v1 的 EndpointSlice 投影。服务名取自输出表达式中的 `metadata.labels["kubernetes.io/service-name"]`。不根据切片名、目标名的前缀或过滤器里的字符串猜服务。不会执行历史表达式。

1. 在单个端点对象内同时要求 `conditions.ready` 为布尔真、`targetRef.name` 合法且存在地址。地址须可解析为 IP，比较时按原字符串精确匹配，可能保守漏掉等价的 IPv6 写法。
2. 分别记录每个服务的目标名与地址组合。只对同页不同服务的共同组合计数。同名多地址、重复切片只计一次目标名。不能把名字、地址和就绪标志拆成独立数组后分别求交集。
3. 端口取自包含该端点的切片。只有在相同目标名与地址上，双方另有相同的端口名、协议和数字端口时，才计入 `with_equal_slice_port`。零代表没查实，可能缺少字段。端点内取到的空端口值不影响已经核实的地址。
4. 按固定清单比较这两个服务预期的应用。两个前端入口共用应用是正常设计，但这项检查不验证实际后端健康。预期不同也可能有部署版本、迁移或共享代理等解释。
5. [归档复核](../scripts/endpoint_overlap_review.py)还核对消息回显、存档、时间坐标。只列出当时已可见的选择器差异。若另一侧没在同一份 Service 查询中出现，则标记为未观测。只输出白名单服务、轮次、计数和固定类别。目标名、地址和查询原文不进入摘要。

## 复现

~~~powershell
python -B -I -S scripts/endpoint_overlap_review.py --out overlap-rows.json
python -B -I -S scripts/endpoint_overlap_controls.py --jq $Jq --out overlap-controls.json
python -m pytest -q tests/test_endpoint_overlap.py tests/test_endpoint_overlap_guards.py tests/test_endpoint_overlap_review.py tests/test_endpoint_overlap_controls.py
~~~

第一条依赖本机学习记录。第二条用[经哈希校验的 jq](../scripts/endpoint_controls.py)运行[固定的合成输入](../scripts/endpoint_overlap_controls.py)。输出请使用新路径。正常共享、同名同地址、地址互换、就绪标记错位、多切片双栈重复、另一个标签伪装成服务名共六组，各运行两种行序和两种外层包装。20 次正常核对，4 次伪造标签来源都被拒判。单元测试无需 jq 或历史文件。
