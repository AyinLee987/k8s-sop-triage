# 用多会话购物车轨迹验证纠错

本实验针对 [购物车调查 v1](BUSINESS_CHALLENGE.md)。只判断已经下单成功、回读仍有商品的会话。时序复杂或同一会话有多次订单时保留原结论，不能直接应用到其他题库。

## 先复核，再独立评分

准备好调查目录 $suite 和仅含每题 JSONL 的 $attempts 后，在仓库根目录执行。每个分支使用新目录。

~~~powershell
$closed = Join-Path $env:TEMP ("closed-" + [guid]::NewGuid())
$extra = Join-Path $env:TEMP ("extra-" + [guid]::NewGuid())
python -m experiments.business.repair review $suite $attempts $closed
python -m experiments.business.repair review $suite $attempts $extra --extra-queries 1
python -m experiments.business.repair compare $suite $attempts $closed
python -m experiments.business.repair compare $suite $attempts $extra
~~~

第一组禁止补查。第二组遇到证据缺口时最多追加一次查询，并与原调查共享每题 5 次查询的上限。管理端先逐项重放，核对原工具返回。复核函数只接收工单、已经看到的结果和原结论，不能读完整观测库或私有答案。两组都写新目录，不改原始轨迹。生成的 receipt.json 固定前后样本的内容摘要，底稿变化会使配对比较失败。

| 结果 | 用途 |
| --- | --- |
| reviews | 逐题给出提交位置、原因、最早具备所需证据的轮次和追加调用。已补查但仍然无法判断时仍保留补查开销 |
| attempts | 供独立评分的新分支。无修改时沿用原轨迹，不能靠事后补入工具结果改善证据得分 |
| summary.json | 复核数、无效轨迹、改动数、补查数、仍然缺证的题数 |
| comparison.json | 同一批题前后是否通过、改对与改错、过度断言和误报的变化。无效与缺交都计入分母 |

## 哪些断言可以纠正

- 同一订单清空调用返回错误，可以判断这次操作失败。无法由此确定数据库层原因。
- 同一请求绑定了其他购物车键，支持调用方传错键。单查原会话看不到这次写操作。
- 清空成功，先读到空车，又观察到用户加购后才读到商品，应区分正常行为和清空未生效。
- 同一订单查不到清空调用，必须检查这次请求的采集范围。完整采集才支持漏调，采样不足时退回未定。

first_sufficient_step 是本规则所用证据齐备的位置。对于只有工具调用、没有中间判断的轨迹，只能定位到最后提交了不受支持的断言。补查产生的新步骤不能算作原 Agent 已见的证据。

## 首轮对照

在同一批 15 道合成衍生题中，独立诊断者使用查询协议共 35 次调用，原始成绩为 15/15，复核保留了全部答案。另一个人为错误对照把 4 个缺失观测的样本全部断言为漏调，成绩为 11/15。只用已见证据即纠正这 4 处，其他 11 份没有改动。再从这些错题移走覆盖率查询后，不补查时 4 处保持未定的复核状态，允许每题补查一次时才能恢复。

这是规则与实验协议的可验证性检查。它既不能说明模型自然发生了四次错误，也不能用来估计生产中纠错能带来多少提升。
