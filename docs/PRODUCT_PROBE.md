# 商品详情页的推荐区是否正常

这个探针适用于 Online Boutique v0.10.3 的独立沙盒。每轮只发一次 `GET /product/{id}`，使用新的模拟会话，不提交表单、不重试、不跟随重定向、不访问图片和链接。只依赖 Python 标准库。推荐列表为空、查商品详情失败和推荐项重复都可能返回 HTTP 200。

## 先验证预期

先独立确认当前目录、商品和推荐策略。示例目录有 9 个不同商品，当前商品在目录内，排除该商品后仍有充足候选。模拟列表取至多 5 个，前端查完全部详情才截取前 4 项。小目录或不同策略需要调整期望。若只有当前一个商品，正常期望可以是 0。探针不从待测响应学习期望。

~~~powershell
python -m pytest tests/test_product_page.py tests/test_product_probe.py tests/test_product_monitor.py
python monitoring/product-probe/check_rules.py --promtool promtool
~~~

如果回环端口 8080 已有独立演示店，可以单次执行以下命令。可替换为其他本地端口或固定的 `http://frontend.boutique.svc.cluster.local`，不支持其他目标、路径和系统代理。默认主商品为 `OLJCESPC7Z`，可传 `--product-id` 指定 10 位大写字母或数字的编号。

~~~powershell
python -IB scripts/product_probe.py --sandbox --base-url http://127.0.0.1:8080 --expected-cards 4
~~~

| 退出码 | 状态 | 解读 |
| --- | --- | --- |
| 0 | ok | 当前响应的推荐数量符合预期，链接目标互异且不含当前商品 |
| 1 | violation | 数量不同、出现重复商品或推荐了当前商品。先确认目录和期望，再看同请求的前端日志 |
| 2 | failed | 未取得 200。连接失败、重定向和主商品加载失败均可能导致这个结果。参数错误也会由命令行返回 2 并写入标准错误 |
| 3 | unknown | 响应不完整、过大、模板变化、会话错位或格式不明，无法可靠计数 |

`visible_cards` 表示在服务端 HTML 推荐位置识别出的完整卡片数。仅当主商品、加购表单、广告位置、演示声明和当前会话均可核验，才将完整空槽视作 0 张。探针不执行浏览器布局、脚本或图片加载，不判断推荐相关性、图片是否能加载或链接目标服务是否健康。异常页面没有计数。默认 5 秒为单次套接字操作超时，页面上限 512 KiB。输出只含状态、固定原因、期望、数量、HTTP 状态和本轮耗时。

## 可选的持续监测

在一次性命令后追加 `--serve` 即可在回环地址的 9191 端口提供 `/metrics`。默认每 60 秒检查一次。抓取只读取上一份完整快照，不会发起新的商品页请求。指标和标准输出不写原始日志、页面、会话、请求编号或商品编号。探针请求会在被测前端和下游产生真实流量和日志，模拟会话使用 `b05e0001-` 前缀。与 V4 和基线采样分开运行。

[沙盒清单](../monitoring/product-probe/sandbox.yaml)默认 **0 副本**，不挂载服务账号令牌。使用的 Python 镜像按标签指定。仅在独立环境准备名为 `boutique-product-probe` 的 ConfigMap，按清单将 `scripts/product_probe.py`、`triage/product_probe.py` 和 `triage/business_probe.py` 分别映射到 `cli.py`、`probe.py` 和 `business_probe.py`。准备好服务发现与 [Prometheus 规则](../monitoring/product-probe/monitor.yaml) 并核对期望后，实验使用 1 个副本，结束后归零。

| 告警 | 触发条件 |
| --- | --- |
| SyntheticProductRecommendationViolation | 最近一次有效测量有明确违规，即使实际与期望都是 4 也可告警 |
| SyntheticProductProbeFailed | 请求失败状态持续 30 秒 |
| SyntheticProductProbeUnknown | 报告无法判断，或指标不完整、状态冲突、计数非法持续 30 秒 |
| SyntheticProductProbeMissing | 已启用但连续 2 分钟没有新鲜快照，包括抓取失败、尚未完成、时间在未来或结果已满 180 秒 |

告警依赖 kube-state-metrics 的期望副本数，缺少该序列时无法区分停用和监控断流。只有同一个抓取目标的状态、时间和计数能相互验证。所有告警位于 monitoring 命名空间，名称以 Synthetic 开头，不进入当前付费诊断路由。探针发现的是一次合成请求的异常，不能外推受影响的用户比例。
