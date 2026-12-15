# 请求里写了 namespace，为何仍然报缺参

24 份学习记录中，5 次 `fetch_pod_logs` 的错误提示都是缺少 `namespace`。逐个核对同一调用的原请求、工具实际收到的参数和模型可见返回，5 次都在解析请求时遇到无效 JSON。它们都写了目标命名空间，工具最终记录的参数却都是空对象。把这类失败当成没有日志，会让后续排除服务的结论失去依据。

固定版 HolmesGPT 的[分派函数](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/core/tool_calling_llm.py#L1052-L1091)把参数初始化成空字典。解析失败后会记录警告。如果重复调用检查放行，工具仍可能收到空字典。[日志工具](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/logging_utils/logging_api.py#L178-L191)先检查命名空间，失败时还没有查询日志后端。直接传合法的 `{}` 也会出现同样报错，只有提示文本时无法归因。

## 在哪一步纠正

运行[本地复核](TRAJECTORY_REVIEW.md)后读 `local/arguments.md`，每条记录的细节在 `local/<编号>/arguments.json` 和 `review.md`。用原数组的调用号找请求，按模型实际看到返回的轮次判断何时能改。原始查询、具体 Pod、调用 ID、修正文和时间值只在内存中使用。

| 学习记录 | 请求轮次与调用号 | 首次可见报错 | 能定位的错误 | 后续同 Pod 对照 |
| --- | --- | --- | --- | --- |
| FL02-r3 | 16 · #28 | 17 | exclude_filter 缺引号 | #30 还改了窗口终点 |
| FL03-r1 | 17 · #33 | 18 | exclude_filter 缺值，无法还原 | #35 还改了包含条件和终点，#44 还改了起点与条数 |
| FL04-r2 | 15 · #28 | 16 | end_time 缺引号 | 没有满足条件的后续日志 |
| FL07-r2 | 8 · #13 | 9 | exclude_filter 缺引号 | #15 还改了起点与条数 |
| FL10-r2 | 20 · #33 | 21 | filter 缺引号 | #34 与补引号后的七项完全相同，第 22 轮看到日志 |

[单次诊断函数](../triage/log_arguments.py)只看发出时的参数。它检查 JSON 首个解析错误所在的单个字段，要求插入一对双引号就能解析成唯一对象。只处理固定结构的 Boutique 查询、已知服务、1 至 100 条、两端都有时区且不超过 15 分钟的窗口及简单筛选词。筛选值缺失时仅在内存中检查其余字段，不生成可发送的请求。合法 JSON、重复键、占位词、复杂正则、其他工具、额外字段均不自动补值。具体范围只用于这一轮离线实验。

判断是否找回证据要等后续返回。复核要求新请求发起时已经看到前一次失败，同一 Pod 的新请求与工具实际参数一致，且能核对可见日志正文和页尾目标。字段顺序可以变化。起止时间、条数、筛选串或空值类型变化都另列。并发发出的查询不能当成看到错误之后的修正。

四次可补引号只证明格式可修。一条等参对照说明原轨迹确实取到了日志，仍无法推断提前一轮发出请求会取到相同内容。没有执行重查、调整复核权限、改写冻结评分或推算正确率提升。

~~~sh
python -m pytest -q tests/test_log_arguments.py
~~~

## 在本地复现上游的处理

[复现脚本](../scripts/log_arguments_repro.py)在编译前逐个核对七份源码的 SHA-256。使用固定提交的源文件，根目录应包含 `holmes/core` 和 `holmes/plugins`，按 Git 原始 LF 字节存放。依赖为 Python 3.11 以上及 Pydantic 2。若同一解释器已安装项目锁定的 Holmes 包，也可将 `--source` 和路径替换为 `--installed`。

~~~powershell
python scripts/log_arguments_repro.py --source C:\temp\holmes-source
python scripts/log_arguments_repro.py --source C:\temp\holmes-source --learn results/holmes_batch/v4-learn-S0
~~~

第一条只跑七组合成请求。第二条另核对本地 FL 学习记录，也可指定其中单个文件。只在内存中回放关联完整且符合上述条件的原始参数，不读取评分或发送请求。采用真实的分派、重复保护、参数转换、工具校验与消息格式化函数。后端替换为计数器，审批、跟踪、注册、截断和结果转换由测试替身处理。未加载上游完整 CLI。

在 546 次日志调用里找到 5 条参数异常，均复现一次解析警告、空参数和零次后端调用。对每条记录单独建立只有这一次失败的历史，再从同一历史分别测试两种动作。

| 动作 | 样本 | 模拟后端调用 | 结果 |
| --- | ---: | ---: | --- |
| 原样重发 | 5 | 0 | 固定版的[重复调用检查](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/core/safeguards.py#L8-L50)均拒绝 |
| 仅补一对引号 | 4 | 4 | 每次接收到七项预期参数，无解析警告 |
| 缺少值 | 1 | 0 | 不构造修正请求 |

这些分支不含历史调查的其他调用。它们只检验请求能否到达后端，无法推断真实日志内容、模型后续动作或费用。
