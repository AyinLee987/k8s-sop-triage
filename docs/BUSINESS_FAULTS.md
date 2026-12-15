# 下单成功但购物车仍有商品

这是一组独立的开发题。五道题用相同的探针、页面、服务版本和合成商品，四种干预都让用户看到下单成功，但购物车没有清空。留一题正常对照，检查排障者会不会强行给出故障。它们不参与原 V4 评分，也不足以估计模型的泛化能力。

## 快速验证

在仓库根目录使用 Python 3.11+、Go 1.23+ 和 .NET 9 SDK。首次需要下载上游源文件与构建依赖。输出目录必须是新目录，建议放在仓库外。

```powershell
python -m experiments.business.lab verify --fetch --out "$env:TEMP\cart-lab-01"
```

有 [Online Boutique v0.10.3 源码](https://github.com/GoogleCloudPlatform/microservices-demo/tree/cd1cb59f6fce3e2ccf08be7cea743e3784932d73) 时可改用 `--source C:\path\to\microservices-demo`，指向含 `src` 的根目录。文件要保留原版字节，包括 LF 换行。两种方式均按 [upstream.json](../experiments/business/upstream.json) 校验每个文件的 SHA-256，替换点必须唯一，生成的代码与上游源码分开。Go 和 NuGet 构建依赖仍可能联网。若仅验证 Python 实现，不下载源码，也不启动服务，使用 `python -m pytest tests/test_business_faults.py`。

`verify` 在临时目录里编译并启动以下程序，各自监听独立的 127.0.0.1 随机端口。无需集群或 Docker，不调用模型。

- 上游 Go frontend，保留请求处理、输入校验和模板，关闭部署信息获取，修改监听方式。
- 上游 Go checkoutservice，保留真实的 [PlaceOrder](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/checkoutservice/main.go#L213-L259) 流程。原版忽略清空购物车的返回错误。
- 上游 .NET cartservice，使用其默认的分布式内存缓存和 [RedisCartStore](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.3/src/cartservice/src/cartstore/RedisCartStore.cs#L63-L75)，不连接 Redis 实例。
- [本地模拟依赖](../experiments/business/overlay/fixture.go)，将购物车调用转发给真实 cartservice 并记录状态，模拟商品、汇率、运费、配送、推荐、扣款和邮件。商品单价 5.17 美元，数量 2，运费 2 美元。没有外部支付或发信。金额检查只比较两个页面。

## 验收与恢复

每次运行先测健康基线，随后随机排列五题。每道题结束都撤销开关，在同一批服务进程上另起一个全新会话复测。最后再模拟两次过期的控制文件，分别验证 Go 和 .NET 的过期保护。共 13 笔合成交易。每笔都要求加购明细、显示金额、订单确认、购物车回读、完整的购物车 RPC 顺序、模拟扣款和邮件事件符合预期。无数据、超时或无法解析不计为成功注入。整批验收通过才导出。

控制文件只在每次临时实验中存在，内容为题号、空格和开始时的 Unix 秒数。两个服务都只对 `b05e0001-` 前缀的测试会话应用开关，在 60 秒后自动忽略。控制文件缺失、时间在未来或开关未识别时走原流程。探针异常退出时也会尝试移除文件并停止本次启动的进程。恢复证明新会话已正常，旧会话的异常购物车不会自动补偿，所有合成数据随内存服务退出销毁。该开关只适合隔离的测试环境，会话前缀不提供身份认证。

| 管理员编号 | 干预 | 任务中能验证的现象 |
|---|---|---|
| B00 | 无 | 同会话清空成功，随后读到 0 行 |
| B01 | checkoutservice 跳过清空 | 完整记录中没有 EmptyCart |
| B02 | checkoutservice 误传订单号 | EmptyCart 成功，但会话键与加购、回读不同 |
| B03 | cartservice 在清空写入前抛异常 | EmptyCart 返回 FailedPrecondition，下单仍成功 |
| B04 | cartservice 未执行写入就返回 | 同会话 EmptyCart 成功，回读仍有 1 行 |

不要强求排障者从 B02 的会话别名猜出参数来自订单号，或从 B03 的状态码猜出特定存储故障。B04 现有证据不能唯一地区分写入无效、读取陈旧等原因。应接受相应的证据边界。

## 盲测与源码构建

- 只把单个 `tasks/<随机编号>/task.json` 提供给诊断者。文件含相同工单描述、页面检查结果和按时间排序的受限 RPC 记录。会话别名每题重新编号。原始 ID、卡号、配置、时间戳与题号均不导出。
- `private/answers.json` 仅供独立评分端使用。不要挂载输出根目录、项目源码、训练记录或本说明文档给诊断者。保留完整 RPC 清单是一项实验前提，生产环境采样丢失时不能直接照搬排除法。
- `python -m experiments.business.lab prepare --fetch --out "$env:TEMP\cart-sources"` 只生成故障变体源码，不运行程序。输出下的 `src/checkoutservice` 和 `src/cartservice/src` 保留上游 Dockerfile 和正常监听方式。只有显式设置 `BOUTIQUE_PROBE_CONTROL` 指向测试控制文件才会激活相应故障。不要将实验镜像部署到真实业务环境。

## 首组独立判分

只把单个匿名 task.json 交给答题者。让其按下表提交 JSON。评估端把每题的回复保存成 `<匿名编号>.json`，所有答卷放在单独的 replies 目录，勿放进任务目录。

| 字段 | 约定 |
| --- | --- |
| object | checkoutservice、cartservice，健康时填 null |
| mechanism | healthy、missing_call、wrong_key、failed_write、ack_without_effect、unknown |
| events | 支持判断的事件编号整数数组，至少引用回读和有区分度的清空操作。对于缺少调用的完整回放，引用扣款成功和最终回读 |
| limitations | 非空文本，说明当前观测还不能区分哪些情况 |

~~~powershell
python -m experiments.business.score $batch $replies --out cart-scores.json
~~~

`$batch` 为 verify 的完整输出目录，留在判分端。评分先用已知用例核对 RPC 序列和页面检查，防止任务文件串题。位置、机制、引用分开记录，三项同时满足才算 joint。缺交和格式无效都留在分母。引用全部事件不算选出有效证据。limitations 仅检查非空，语义仍需独立复查。failed_write 的可观测含义是清空明确失败，不能据此推断底层存储原因。

首轮在看到五份完整回放、提供机制词表的情况下，独立诊断者五份均满足上述条件。这只说明本组适合检查管道能否区分几种情况。事件位置固定且证据完整，不能用来证明通用推理能力。评分实现与首次试答在同一开发阶段完成，不作为封闭评测。
