# Online Boutique 业务正确性探针

只需要观察推荐区时，可使用[商品页只读探针](PRODUCT_PROBE.md)。下文介绍会发起模拟订单的结账探针。

用于独立演练环境。每轮使用全新的模拟用户，下单一次，比较购物车与订单页的展示总价，随后读取同一购物车。即使 HTTP 200，购物车残留也会被记录。无需模型、kubeconfig 或新的集群读权限。运行代码只依赖 Python 标准库。

## 先在本机验证

从项目根目录执行，测试只访问临时回环 HTTP 服务。它包含下单成功、购物车残留、金额变化、会话切换、请求中断和重复抓取指标等用例。

~~~powershell
python -m pytest tests/test_business_probe.py
~~~

只有确认目标运行 Online Boutique v0.10.3 且支付、邮件和配送全是模拟服务，才传入 --sandbox。该参数允许真实的 HTTP 写请求。仅支持固定的集群内演示服务地址或 http://127.0.0.1 加显式端口。探针不接收支付信息或外部 Cookie，不使用系统 HTTP 代理，不跟随重定向，不会重试订单。初始页需要显示演示店声明、空购物车和当前随机会话。页面检查不能证明后端一定使用模拟服务，部署前仍需核对。

如已有独立演示店运行在回环端口 8080，可单次调用。换端口时改为对应的实验实例。

~~~powershell
python scripts/business_probe.py --sandbox --base-url http://127.0.0.1:8080
~~~

单次示例输出如下。输出和指标都不包含订单号、会话 ID、页面正文、地址、卡号或下游报错原文。上游服务自身仍可能记录模拟请求，须按实验数据处理。

~~~json
{"status":"violation","stage":"done","checks":{"cart_contents":"pass","display_total":"pass","cart_cleared":"fail"},"reason":"","http_status":200,"duration_seconds":0.142}
~~~

| 退出码 | status | 解释 |
|---|---|---|
| 0 | ok | 三项检查都确定通过 |
| 1 | violation | 至少一项业务约束失败，即使后续又有请求失败也保留已证实的异常 |
| 2 | failed | HTTP 状态、重定向或连接异常。命令参数非法也以 2 退出，但只打印用法，不生成结果 |
| 3 | unknown | 页面结构、会话或价格无法可靠辨认，或新会话已有商品。未观察到的检查标 unknown |

stage 记录停止时的阶段，http_status 记录最近一次请求的状态码。若订单请求中断，无法判断订单是否完成，切勿自动重发。探针不会清理残留，以免抹去调查证据。持续运行会产生模拟订单和缓存键，演练结束后停止。

若在下单阶段连接中断、超时、确认页不可识别或收到意外 HTTP 响应，输出额外的 `checkout_unconfirmed=true` 和 `advice`。v0.10.3 的 422 来自请求 PlaceOrder 前的表单校验，因此不加此提示。仍保留原 status 和退出码。后续购物车读取失败与下单未确认分开处理。见[三种结账 500 的本地复现](POST_ORDER.md)。

## 检查边界

核对了 v0.10.3 的 [HTTP 路由](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/main.go#L150-L156)、[会话处理](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/middleware.go#L85-L109)、[购物车](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/templates/cart.html)、[订单页](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/templates/order.html)和[页脚](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/templates/footer.html)。适配默认根路径、英文模板、美元。模板变化需要重新验证。

| 顺序 | 请求 | 判据 |
|---|---|---|
| 1 | GET /cart | 新 UUID 会话，确认初始为空。后续每个 HTML 页都核对会话 |
| 2 | POST /cart | 默认 OLJCESPC7Z 两件，响应须为 302 且 Location 为 /cart |
| 3 | GET /cart | cart_contents 检查只有指定 SKU 和数量，不符合就停止下单 |
| 4 | POST /cart/checkout | 必须有完整订单确认块。display_total 比较购物车含运费总价和确认页 Total Paid |
| 5 | GET /cart | cart_cleared 只在明确看到空购物车时通过。仍有商品即为异常 |

可通过 --product-id 和 --quantity 选择其他商品与数量。当前只比较**展示金额**。[前端会用订单明细和运费重新计算 Total Paid](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/frontend/handlers.go#L380-L384)，因此无法据此确认支付服务收到的扣款金额，也识别不了两页同时算错。若要验证模拟扣款需独立的、已脱敏的模拟支付记录。

该探针能报告购物车残留，无法独自区分下单时未调用清空、传错用户、写入失败和成功返回却仍读到旧数据。需要结合调用记录验证具体原因。

## 周期采集

~~~powershell
python scripts/business_probe.py --sandbox --base-url http://127.0.0.1:8080 --serve --interval 60 --port 9190
~~~

默认仅在 127.0.0.1 暴露 /metrics。每分钟一轮，顺序执行，不会并发下单。抓取指标只读取上一次发布的完整结果。--timeout 默认 5 秒，控制每次套接字操作的超时。指标中的枚举值固定，不随请求和用户变化。

| 指标 | 用法 |
|---|---|
| boutique_probe_runs_total | 按 status 计数，可用各状态五分钟增量计算成功率。无运行时保留空值 |
| boutique_probe_violations_total | 按 check 统计已证实的违反次数 |
| boutique_probe_last_check | 每项检查最近一次 pass、fail 或 unknown 的 0/1 状态 |
| boutique_probe_last_status | 最近一次整体结果的 0/1 状态 |
| boutique_probe_last_finished_seconds | 最近一次结束的 Unix 秒，首次运行前为 0 |
| boutique_probe_last_duration_seconds | 一轮总耗时 |
| boutique_probe_checkout_unconfirmed_total | 本进程未确认的结账尝试累计数 |
| boutique_probe_last_checkout_unconfirmed_seconds | 本进程最近一次下单未确认的结束时间，尚未发生时为 0 |
| boutique_probe_last_checkout_unconfirmed | 最新一笔是否下单未确认，首次完成前不输出 |

SyntheticCheckoutUnconfirmed 在下一次有效求值时触发，要求最近一次未确认尝试和当前探针结果均在 180 秒以内，且目标已启用。新会话成功不会确认上一笔订单。进程重启会清空记录。该告警只提供短期提醒，需要另行核对交易记录。

[监控样例](../monitoring/business-probe/monitor.yaml)按 60 秒探测、15 秒抓取设计。业务告警需要 180 秒以内的新结果，同一探针连续 1 分钟失败或无法判断会触发通用告警，期间两种状态切换会延续计时。该告警不再带 status 标签，具体状态见原始指标。探针停报另行报警。参见[计时与标签变更](PROMETHEUS_CHECKS.md#结账观察中断如何计时)。默认 Synthetic 开头，避开现有自动调用模型的 Boutique 路由。样例不修改原告警规则。探针的流量仍会进入上游日志，可能影响原延迟和 500 告警。会话前缀 b05e0001-，User-Agent 为 boutique-business-probe/1。请在独立实验窗口运行，停用付费诊断或使用仅记录模式，避免与旧 V4 基线混跑。

## 可选的集群内沙盒

以下文件需在选定的独立演练集群中使用。要求已安装 kube-prometheus-stack，且监控用 monitoring 命名空间已经存在。先确认上下文，别在共享集群直接运行。代码通过 ConfigMap 仅挂载两份 Python 文件。Pod 不挂载服务账号令牌，使用非 root、只读文件系统和单副本。样例初始副本数是 0。检查完模拟服务和告警路由，再显式扩容。

~~~powershell
kubectl config current-context
kubectl -n monitoring create configmap boutique-business-probe --from-file=cli.py=scripts/business_probe.py --from-file=probe.py=triage/business_probe.py --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f monitoring/business-probe/sandbox.yaml
kubectl -n monitoring scale deployment/boutique-business-probe --replicas=1
kubectl -n monitoring rollout status deployment/boutique-business-probe --timeout=120s
kubectl -n monitoring logs deployment/boutique-business-probe --tail=3
kubectl apply -f monitoring/business-probe/monitor.yaml
~~~

演练结束后，撤下这组专用监控规则和抓取配置，再将探针缩容至 0，以免故意停报触发告警。配置更新后先停止旧副本再扩容，让新的解释器加载文件。

~~~powershell
kubectl delete -f monitoring/business-probe/monitor.yaml --ignore-not-found
kubectl -n monitoring scale deployment/boutique-business-probe --replicas=0
~~~
