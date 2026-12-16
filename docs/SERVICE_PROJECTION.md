# 购物车报价失败后，怎样检查 Service 选中了谁

排查 `GET /cart` 的 500 时，先看前端哪次调用失败，再核对对应 Service 的选择器。固定的 [v0.10.3 清单](../boutique/kubernetes-manifests-v0.10.3.yaml) 里，`shippingservice` 和 `paymentservice` 都用名为 `grpc` 的 TCP 端口，都是 50051 转到 50051。四个端口字段全都正确，选择器仍可能配错。

## 历史上实际查到了什么

[调用侧分析](CART_QUOTE.md)能确定前端在请求配送报价时收到了 `Unimplemented`。下表按模型轮次列出该页最早何时可见、何时发起 Service 查询、何时能看到查询结果。序号是各次独立调查内的工具调用号。

| FL 调查 | 报价错误首次可见 | Service 查询 | 选择器首次可见于该次回包 | 四个端口字段 |
| --- | --- | --- | --- | --- |
| 06 第一遍 | #6，第 4 轮 | #7，第 4 轮 | 第 5 轮 | 一致 |
| 06 第二遍 | #8，第 6 轮 | #9，第 6 轮 | 第 7 轮 | 一致 |
| 06 第三遍 | #10，第 6 轮 | #12，第 6 轮 | 第 7 轮 | 一致 |
| 同一遍复查 | 同上 | #13，第 7 轮 | 第 8 轮 | 未取端口 |

四行里 `shippingservice` 的 `spec.selector.app` 都是 `paymentservice`，清单期望 `shippingservice`。第三遍的第二次返回只重复了同一个配置差异。三个调查都已经沿着相关方向查过了。适合用这条规则复核报告是否把客户端错误写成了配送方法内部故障，不能把上述查询当作新提示带来的收益。

**能证明的范围**是查询返回时的选择器与固定版本清单有差异。可见轮次描述模型拿到证据的顺序。证据尚未把报错的那笔请求与某个 Pod 配对，配置可能在报错后变化，还要核对部署版本、端点、实际接收端及方法进入记录。若已有其他版本或合法路由变更，应先更新对照清单。未修改原判分、模型输入或集群。

后续可用[同一页内的就绪端点对照](ENDPOINT_OVERLAP.md)检查哪些目标名与地址实际同时出现。

## 怎样避免误读投影

[复核脚本](../scripts/service_projection_review.py)只读既有的 24 条 FL 轨迹。模型可见的参数回显、调用号、工具名、成功回包和存档结果须相符。前一次调用错误按逻辑服务匹配，且必须在此次查询发起时已可见。同轮并发或后来才出现的错误不回填。最终报告格式有问题时，已经核实的工具回复仍可检查。

[字段检查](../triage/service_projection.py)限定在 boutique 的 core/v1 Services，逐行核对 `.metadata.name` 与 `.spec.selector`。只接受固定组合的直接取值，不能从输出键名推断来源。不执行历史表达式，也不靠过滤条件猜没有返回的服务。未知的名称、重复的服务、多标签选择器和不吻合的投影形状都使本页无法判断。清单里的 `frontend-external` 合法选择 `frontend`。

21 次有非空回包的查询中，15 次可检查，3 次缺少直接字段对，3 次包含暂不支持的表达式。共检查 156 行，其中 68 行四个端口字段都匹配，76 行只核对了部分字段，12 行没取端口。未投影和不可解析的字段都不算通过。重复查询使这些数字不能用作独立故障样本数或诊断准确率。

## 两次查询结果不一致时怎样判断

假设第一份 Service 回包里，配送服务选择了支付应用。第二份回包中它又选择了配送应用。此时再发现两种服务共享一个就绪端点，如果只把第一份配置差异关联到端点，就会漏掉反向证据。

从第二种取值可见的那轮起，相关 Service 回包和[共享端点](ENDPOINT_OVERLAP.md)会加上 `selector_conflicts`。按同一调查和 Service 名称分组，保留每次已核实的调用号、最早可见轮与 `app` 值。原先和清单的逐行比较以及端点页的 `selector_checks` 仍保留。选择器前后一致但都偏离清单时，只显示清单差异。

仅核对本次 Service 查询中出现的名字，或当前切片页里确实共享就绪端点的那些服务。不会把另一次调查、其他服务或者未来才到达的回包拼进来。相同可见轮里的调用号只用于定位。回包顺序无法说明哪份配置生效，也无法确定事发时哪台实例处理了请求。

[合成测试](../tests/test_selector_conflicts.py)覆盖正常与颠倒顺序、同轮、等待中、延迟、之后才可见的配置、与清单一致的回包及多组冲突。原有 15 份可核对的历史回包未发现这种冲突。可在[查询回放](TRAJECTORY_TIMELINE.md#从端点回到配置再回到前端报错)中按调用号来回查看。

## 本地复现

```console
python -B -I -S scripts/service_projection_review.py --out service-rows.json
python -B -I -S scripts/service_projection_controls.py --jq /path/to/pinned/jq --out service-controls.json
python -m pytest -q tests/test_service_projection.py tests/test_service_projection_guards.py tests/test_service_projection_review.py tests/test_service_projection_controls.py
```

第一条仅在有原始 FL 记录的本机运行，摘要留在本地。第二条只使用[固定校验值的 jq](../scripts/endpoint_controls.py)和公开合成输入，测试无需任何故障存档。请使用新文件名。

[对照程序](../scripts/service_projection_controls.py)分别使用正序、反序和两种输出包装。以下每行都运行四次。

| 输入与取值方式 | 每次预期 | 实测 |
| --- | --- | --- |
| 正常配置，直接读取 | 三行无差异 | 相符 |
| 两个服务互换选择器 | 两处选择器差异，端口都正常 | 相符 |
| 只改配送目标端口 | 一处端口差异，选择器都正常 | 相符 |
| 从正常输入用条件分支制造互换结果 | 与真实互换输出完全相同，因取值方式拒判 | 相符 |

合成对照检验的是工具输出能否支持所述配置结论。这里没有再调用排障模型，也没有验证模型是否能据此改对最终答复。
