# 同一条 jq 查询，为什么有时会在 `//` 处编译失败

对象字段要给缺失值提供默认值时，可以把整个字段值表达式放进括号。例如在手写的合成样例里，两种写法只差这对括号。

~~~jq
{owner: .metadata.labels["sample.test/owner-id"] // "unset"}
{owner: (.metadata.labels["sample.test/owner-id"] // "unset")}
~~~

遇到 `unexpected //, expecting '}'` 时，先核对**实际执行工具的 jq 版本**和报错所在的字段。开发机上能跑通，同一查询在工具环境里仍可能无法编译。[1.7.1 的对象字段语法](https://github.com/jqlang/jq/blob/jq-1.7.1/src/parser.y#L899-L949)与 [1.8.1 的语法](https://github.com/jqlang/jq/blob/jq-1.8.1/src/parser.y#L863-L931)不同。上面的例子用于解释语法，下面的数字来自独立运行的合成试验。

## 三个固定版本的实测

[对照程序](../scripts/jq_compat_controls.py)使用固定的四种结构。分别是直接取字段、带引号的输出键、含容器列表的多字段对象和嵌套对象。每种结构分别检查正序、倒序、没有匹配对象。每组只改一对括号，两边使用相同的输入。共执行 72 次。

| Linux AMD64 | 不加括号编译失败 | 不加括号且输出相符 | 加括号且输出相符 | 加括号核实的返回行 |
|---|---:|---:|---:|---:|
| jq 1.6 | 12/12 | 0/12 | 12/12 | 72 |
| jq 1.7.1 | 12/12 | 0/12 | 12/12 | 72 |
| jq 1.8.1 | 0/12 | 12/12 | 12/12 | 72 |

每种结构有九类输入。缺键、`null` 和 `false` 走默认值，`true`、数字零、空字符串、空数组、空对象和普通字符串保留原值。另放一个不应入选的对象。逐一核对值、JSON 类型、行序、标识和嵌套数据。若业务上要区分缺失、`null` 和 `false`，这两种写法均会丢失区别。无匹配对象也可能编译失败，不能解释为没有资源。

学习记录有一例 jq 编译诊断指向同类写法。历史记录不能锁定当时所用的 jq 版本。没有执行历史表达式、推断历史替代结果、访问集群或调用模型。实验也没有测试所有 jq 语法或其他构建。

## 本地复现

在 Linux AMD64 环境使用 Python 3.11 或以上。分别准备来自上游发行页的 [1.6 jq-linux64](https://github.com/jqlang/jq/releases/tag/jq-1.6)、[1.7.1 jq-linux-amd64](https://github.com/jqlang/jq/releases/tag/jq-1.7.1) 和 [1.8.1 jq-linux-amd64](https://github.com/jqlang/jq/releases/tag/jq-1.8.1)。命令不联网。程序逐个核对大小、SHA-256、版本，仅在临时目录使用核对过的副本执行内置合成样例。程序不接受外部查询，输出文件需要使用新路径。[Deployment 投影实验](TABLE_COLUMNS.md#如何保留第二个容器的位置)也明确指定这三个版本。其余默认对照继续固定使用 1.8.1。

~~~sh
python3 -I -S -B scripts/jq_compat_controls.py \
  --jq16 ./1.6/jq-linux64 --jq171 ./1.7.1/jq-linux-amd64 \
  --jq181 ./1.8.1/jq-linux-amd64 --out ./jq-compat.json
python3 -B -m pytest -q tests/test_jq_compat_controls.py
~~~

校验值来自[1.6 校验清单](https://raw.githubusercontent.com/jqlang/jq/master/sig/v1.6/sha256sum.txt)、[1.7.1 校验清单](https://github.com/jqlang/jq/releases/download/jq-1.7.1/sha256sum.txt)及[1.8.1 校验清单](https://github.com/jqlang/jq/releases/download/jq-1.8.1/sha256sum.txt)。单测可在没有 jq 的环境运行，实际版本对照须另跑第一条命令。

## 在本地分派复核中核对

~~~powershell
python -B -I -S scripts/dispatch_review.py --run FL09-r2 --turn 14 --static-checks
python -B -I -S scripts/dispatch_review.py --learn --static-checks --compare-replies --json
~~~

[可选检查](DISPATCH_REVIEW.md#首次查询也能提示的写法)只使用发出前已知的请求。它识别对象字段中一个简单路径直接回退到字符串的写法，保留其他字段和引号内的标点。遇到注释、插值、多个默认值、嵌套过深或超过 8192 字节时不给建议。它不验证整个程序能否编译，不执行表达式，也不生成待执行的草稿。

FL09-r2 的第 28 个请求在第 14 轮即可提示核对版本和取值意图。原始编译错误到第 15 轮才可见。回看时要求可见回复与同一请求的存档一致，只有单条诊断明确指向该运算符、回显完整对应原式时才计入具体错误吻合。此前没有关于运行版本的确认信息。即便改写后可编译，也无法据此判断所取字段是否符合排障目的。

## 补括号以后是否会多读分页

在与上面相同的三个固定 jq 版本下，使用[查询对照实验](QUERY_ARGUMENTS.md#本地复现)的 Holmes 固定源文件与依赖，另选一个输出文件。

~~~bash
python3 -B scripts/deployment_fallback_controls.py --source "$HOLMES" \
  --jq16 "$JQ16" --jq171 "$JQ171" --jq181 "$JQ181" --out deployment-fallback.json
~~~

[分页对照](../scripts/deployment_fallback_controls.py)使用手写的 Deployment 查询，按名称取三个对象，提取名称、注解与普通容器中的探针。两边只相差包住注解默认值的一对括号。固定版 Holmes 经过分派、查询模板和可见回包核验，集群列表由本地模拟。分别检查单页、第一页只有未入选对象、跨页顺序颠倒、没有目标名称、空列表。给定缺键、空值、布尔值、零、空字符串、数组、对象、普通文本。非字符串注解仅用于检查 jq 的类型行为。

| 每种写法各 11 次 | 编译错误 | 模拟资源页读取 | 处理对象 | 输出对象 |
| --- | ---: | ---: | ---: | ---: |
| 1.6 和 1.7.1 原式，各自统计 | 11 | 11 | 0 | 0 |
| 1.6 和 1.7.1 补括号，各自统计 | 0 | 17 | 37 | 27 |
| 1.8.1 原式和补括号，各自统计 | 0 | 17 | 37 | 27 |

66 个请求共读取 90 页。旧版编译错误时外层调用成功，正文带完整编译诊断。处理对象数为零，但每次都先读过一页。补括号后两页输入均能继续读取第二页。逐条核对模拟资源路径、续页参数、容器和字段类型。三个版本补括号的输出完全相同，1.8.1 的原式也一致。不能因此认定历史查询使用某个具体版本，或假设修复不影响费用。

## 版本已知时能否生成副本

[独立的待发预览](../triage/deployment_fallback.py)只接受宿主明确提供的 `jq-1.6` 或 `jq-1.7.1`。调用端要核实执行工具所用的二进制版本，不能从用户输入、模型回复、报错或开发机上的版本猜测。已知 `jq-1.8.1` 无需修改，版本不明时不提供副本。普通静态检查仍然只作提示。

对可信、未签名、尚未发送的合并响应，可单独调用 `dispatch_response.prepare_deployment(history, response, jq_version=...)`。只处理一个请求，要求 boutique 命名空间、deployments 资源、无标签及字段筛选、三个不同名称的等值条件、一次注解路径回退到字符串和一组普通容器的名称及两个不同探针。拒绝额外运算、重复键、未知签名、序号不符或与既有请求参数重复的改稿。除了给表达式加一对括号，所有已解码参数保持一致。不会执行请求，审批和重试均由原流程处理。

在 24 份学习记录的 475 个待决位置中，只有 1 处在假定旧版本时能生成副本。未发现后续参数与副本一致的回包。原执行端版本未知，不能计为实际修复或直接加到覆盖数中。即使能够执行，`//` 仍会把缺键、空值与 false 合并。

## 版本条件在完整循环里是否生效

使用[固定的 SDK 和缓存计数代码](DISPATCH_REVIEW.md)以及上面的三个 jq 文件，在离线环境运行以下对照。实验脚本只向内存中的固定 Holmes 分派方法注入选择器。真实安装和默认排障流程保持不变。

~~~bash
python3 -B -m scripts.deployment_stream_controls --source "$HOLMES" \
  --cache-source "$LLM_SOURCE" --jq16 "$JQ16" --jq171 "$JQ171" --jq181 "$JQ181" \
  --out deployment-stream.json
~~~

[选择器](../triage/deployment_stream.py)每次调查只允许改一次，要求全新、无压缩、检查过各个原始选择、历史连续、提供唯一查询工具。查询版本由宿主提供，实验用摘要和版本均校验过的文件。后端对参数与预置常量进行比对，再用预置表达式查询模拟分页，避免执行响应提供的任意代码。

[198 次循环](../scripts/deployment_stream_controls.py)覆盖 3 版、原流程与未知版本和明确版本 3 种策略、11 份输入、两种探针次序。每次只分派 1 条请求，核对合并消息、历史写入、调用参数、用户可见正文、结构化回包、下一轮输入及结束事件。未知版本的 66 份历史和回包都与原流程一致。明确为 1.8.1 的 22 份也不变。明确为旧版的 44 份各只改一次，编译错误从 44 降至 0，读取从 44 页增至 68 页。其中 8 份合法空结果，其余 36 份各选出 3 个对象。回复由测试固定，未验证模型最终会如何解释这些证据。
