# 怎样确认用户请求已经恢复

本页说明 triage/remediate.py 中 observe 和 improved 对**新采集窗口**的处理。既有 V4 记录、判分结果和历史提示词不做重写。新旧口径请分开报告，尤其是拒卡、4xx 和仅下单变慢的案例。

## 先核对同一次请求

Online Boutique v0.10.3 的 [frontend 中间件](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/middleware.go#L53-L82) 为每个请求生成 http.req.id。请求结束时写入 request complete，[错误处理器](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/handlers.go#L534-L550) 用同一日志上下文写入 request error。一次会话可产生多次订单，不能按会话抵扣失败。

1. 每次轮询从 kubectl 的 --since-time 窗口重新读取，不把上一次轮询的错误累计到本次。排除 V4 两个固定模拟会话、业务探针的 b05e0001- 前缀和 [Kubernetes 健康检查](HEALTH_SCOPE.md)。
2. 同一请求 ID 的重复完成记录只计一次，重复数记入 duplicate_requests。若路径、状态、耗时或会话相互矛盾，整窗不能用于确认恢复。完成行内出现重复 JSON 键同样阻止恢复。错误行内的重复键不能用来抵扣下单失败。
3. 只核销下单路径中状态恰好为 500、并且能与同 ID 的拒卡错误对应的请求。多条拒卡日志最多核销一次。错误行先后顺序不影响结果。其他路径、不同 ID、非 500、4xx 和 502 等不会因此被核销。
4. 旧日志中的下单和拒卡均不带 ID 时，兼容原来的按条数估算，上限为本窗无 ID 的下单 500 数。这部分单独记入 legacy_card_rejected。没有 ID 就不能消除重复或跨窗归属的歧义。出现带 ID 的下单或拒卡时，不再用这种估算抵扣未配对的 500。

例如，订单 A 被拒卡并输出两次相同错误，订单 B 连接失败，两个请求最终均返回 500。新口径记下单失败 2 次、拒卡 1 次，仍有 1 次故障待处理。

## 何时给出恢复结论

| 条件 | 要求 |
|---|---|
| 读日志 | 命令成功。失败时即使收到部分 stdout 也不采信 |
| 数据质量 | 完成行必须有有效路径、最终 HTTP 状态和非负有限耗时。损坏的完成行、同 ID 的冲突会设置 observation_error，仍可看 invalid_requests 排查数据缺口 |
| 样本与全站延迟 | 至少 30 条用户请求。耗时 ≥180 ms 的占比 ≤2%，按原始计数比较，避免 1/49 被显示值 0.020 掩盖 |
| 下单 | 至少一次 2xx。所有非 2xx 都计入 checkout_failed，扣掉已核销的拒卡后不得再有失败。只有正常拒卡、没有成功订单时也不能宣告恢复 |
| 服务器错误 | http_500 延续旧字段名，统计所有 5xx，扣掉已核销拒卡后为零 |
| 下单中位数 | 所有下单请求的耗时中位数 ≤200 ms。偶数个样本取两个中间值的均值，200.5 ms 不能事先取整成 200 |

下单阈值参照 [BoutiqueCheckoutSlow](../monitoring/loki-rules-boutique.yaml)。告警使用五分钟窗口并要求持续两分钟，修复验收仍使用自己的采集窗口。Loki 规则本身没有被替换成按请求 ID 联结。2xx 表示 HTTP 层成功，验证金额或购物车是否清空仍需[业务探针](BUSINESS_PROBE.md)。

improved 决定某项操作是否有证据值得保留，可以承认部分改善。修复下单 500 后能成功下单但仍慢，可以保留该动作，resolved 仍为假。若支付正常时一次改动把下单从正常拖到超过 200 ms，即使首页明显变快也不接受。无成功订单、资料损坏和把下单 500 换成 422 均不能用来证明错误消失。保留不含下单次数字段的旧摘要比较逻辑，不能据此推断当时一定有成功订单。

### 怎样判断慢请求占比至少减半

慢请求占比原来至少为 4%，且操作后至多为原来的一半，才满足部分改善中的延迟条件。还需满足流量、成功下单和错误数要求。用两轮的原始计数直接比较。显示给人的三位小数比例只用于展示。

| 改动前后 | 显示比例 | 精确判定 |
| --- | --- | --- |
| 4/30 到 2/30 | 0.133 到 0.067 | 正好减半，应通过 |
| 15/31 到 8/33 | 0.484 到 0.242 | 496 大于 495，尚未减半 |
| 4/101 到 1/51 | 0.040 到 0.020 | 初始比例未达到 4% |

每组都保留同一个非下单 503，防止“已恢复”或“错误消失”提前通过。新采集缺少原始计数、计数非法或前后口径不同，均不能证明改善。没有版本标记且只保留比例的历史摘要继续按已有比例比较。

## 操作校验和离线复验

CPU 上限的两种写法执行同一个 4 核边界。允许 10m 到 4000m 或 1 到 4 个整核。环境变量名称、值和 Service 标签完整匹配，拒绝尾换行。set_env 必须显式提供字符串值，空串与缺少字段不同。

~~~powershell
python -m pytest tests/test_recovery_precision.py tests/test_health_traffic.py tests/test_observation_integrity.py tests/test_remediate.py tests/test_loop_e2e.py tests/test_holmes_loop_verification.py tests/test_fix_records.py
~~~

这些测试使用生成的日志和内存集群，不需要模型、集群访问或真实用户数据。
