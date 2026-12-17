# 诊断结论与可核实的 Service 证据

这里测试项目自带的规则诊断器和代码 SOP 分支。Holmes 的查询提醒、历史成绩与隐藏评估集均不参与计数。只在内存中用项目的 FakeCluster 模拟 kubectl 返回值。所有条件下都从诊断入口运行，检查最终对象、字段和值。给代码 SOP 的模型判断来自预先写定的回复。

## Service 回包不完整时应当给出什么判断

Redis 副本为零、Service 端口错误、只有客户端连接失败可以出现相同的客户端报错。把读取 Redis Service 的结果换成 API Service、读取失败或大到被截断的回包时，不能把其它对象的选择器或缺失的字段当成配置偏差。原有规则在对象错配和截断时都会误报选择器错误。端口故障恰好有相同的故障类别和对象，但引用的原因仍然错误。

- [工具层](../triage/tools.py)先校验 Service 的类型、名称和已返回的命名空间，再读取对应端点。错配时只返回错误。
- [公共 SOP](../triage/agents/sop_steps.py)单独检查 selector、targetPort 和就绪端点。缺失的字段列入 `service_unknowns`。只要其它字段仍可独立核实，就保留对应的偏差。协议之外的多端口回包先保留未知，不能按照列表首项判错。
- [规则分支](../triage/agents/rule_baseline.py)仍可根据副本为零定位 StatefulSet。若仅有客户端连接错误和不完整的 Service 证据，保留未确定。基线核对缺少关键字段时也不能认定全部正常。
- [代码 SOP](../triage/agents/code_sop.py)的基线决策会看到缺项。模型返回无故障时仍需核对 Service 是否有证据缺口，空白或无法识别的决策也不能默认通过。其它模型结论没有在此做全面的事实核查。

可运行 `python -B -m pytest -q tests/test_sop_service.py`。测试包括完整对照、八种读取异常、部分字段可用及固定判断。工作负载和 Service 都是实验室应用，未测线上分布。

## 端点名单过长时怎样保留可核实的配置

在默认 6,000 字符上限内能完整返回时，仍提供 `ready_endpoints`。只有名单导致超长且所有条目都有可读名称或地址时，才尝试省略整个名单，返回 `ready_endpoints_omitted=true` 与正整数 `ready_endpoint_entries`。计数按回包中的就绪条目累计，不可当作独立 Pod、地址或健康实例的数量。其他字段保持不变。省去名单仍超长时继续按原逻辑标记截断。消费方若同时看到名单和省略标记、缺少计数或类型不对，就保留缺证据状态。

[同一段回放程序](../tests/sop_service_replay.py)用四组内存场景跑原样、名单变长、错对象和读取失败。长名单组把同一个切片复制为 600 条，不增加真实成员。Redis 副本为零时没有就绪成员，作为不触发压缩的对照。下表只列长名单组。

| 控制条件 | 54e6bcf 原实现 | bc0446a 核对证据 | 另保留配置与计数 |
| --- | --- | --- | --- |
| 健康 | 误报 selector | 未确定 | 未发现故障 |
| 只有客户端连接错误 | 误报 selector | 未确定 | 未确定 |
| Redis Service 的 targetPort 为 6380 | 错引 selector | 未确定 | Service/redis 的 targetPort 为 6380 |
| Redis 副本为零 | StatefulSet/redis | StatefulSet/redis | StatefulSet/redis |

三个版本各用 32 次工具调用、37 次模拟底层读取，和原样名单相同。前三组 Redis Service 回包从截断的 6,000 字符降到 199、199、196 字符。副本为零的对照仍为 158 字符。未测模型 token 或线上准确率。程序按固定前缀核对证据类型，不依赖历史题答案。

在可信的项目检出目录运行 `python -B -I -S tests/sop_service_replay.py`。比较旧版本时，切换到对应的独立检出目录，把命令中的脚本改成同一份新版脚本的绝对路径。另可运行 `python -B -m pytest -q tests/test_sop_service_size.py` 验证刚好达到字符上限、超出一字符、重复请求命中缓存和非法标记等情形。
