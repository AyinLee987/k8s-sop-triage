# 从 jq 的返回值判断 EndpointSlice 证据够不够

FL05-r2 第 14 次查询返回了 12 个切片。每个切片的端口列表里都有端口号，每个切片下的端点记录却都返回空端口数组。拿到列表以后还得检查取值层级。这一次不需要重查集群，在同一回包里就能找到对应切片的端口。

[EndpointSlice 的 API 定义](https://kubernetes.io/docs/reference/kubernetes-api/discovery/endpoint-slice-v1/)把端口列表放在切片上，端点里的地址是字符串数组。端口列表可能为空。每个切片的端口只对应该切片内的端点。[核心 v1 Endpoints](https://kubernetes.io/docs/reference/kubernetes-api/core/endpoints-v1/) 的地址对象才有 ip 字段。下面的约束只应用于已核实的 discovery.k8s.io/v1 EndpointSlice 查询。

## 先确认错误发生在哪一步

从 24 条 FL 学习轨迹的[查询复核](QUERY_REVIEW.md)中筛出 23 条轨迹、31 次可核对的 EndpointSlice jq 查询。其中 21 次结果非空、1 次无报错但列表为空、9 次 jq 明确报错。按调用编号去重，19 次需要复核，分布在 14 条轨迹内。

| 可见结果 | 次数 | 下一步 |
| --- | ---: | --- |
| 取 .ip 引起字符串索引错误 | 7 | 去掉地址字符串后的 .ip。其中两次还在端点内取端口，要一起检查 |
| 遍历空值且在端点内使用必选端口迭代 | 2 | 核对迭代层级。改为在所属切片读取 |
| 有结果但逐端点读取的端口全部缺失 | 8 | 按原对象核对。31 个端点字段是 null，另外 31 个是空数组 |
| 地址列表命名为 ready | 1 | 12 个地址未经就绪条件筛选，不能直接当作已就绪端点数 |
| 有错误取值写法但列表为空 | 1 | FL04-r3 第 34 次查询无法确认是否触发了错误路径，不能算第 10 次运行错误 |
| 在规则覆盖范围内未发现上述现象 | 8 | 不等于完整排查 |
| 投影形式超出当前规则 | 4 | 保留未判断 |

62 个字段是返回记录数，同一对象可以在不同轮次或调查中重复出现。只有 FL05-r2 第 14 次的同一回包有直接的切片端口号对照。另 7 次仅知道从错误层级取了空值，无从还原当时的端口号。不能依据这些空值排除服务故障、断言缺少后端或要求扩大查询权限。

FL05-r1 第 30 次查询在第 16 轮出现字符串索引错误。第 31 次仅删除了三个字符 .ip，第 17 轮看到 12 个地址。两次查询时的集群状态可能不同。后一次仍然把地址列表命名为 ready。名称没有赋予该字段就绪语义，需要单独核对每个端点的 conditions.ready，不能把地址条数直接当成健康实例数。

## 如何修查询

下例只示范投影部分。原有命名空间、选择器和切片过滤条件仍需保留。先绑定当前切片，再读取其端点。

~~~jq
.items[] as $slice
| $slice.endpoints[]
| {addresses: .addresses, ready: .conditions.ready, ports: $slice.ports}
~~~

保留 ready 原值，不把 false 改成默认值，也不对缺失条件作业务健康推断。查看同一回包已有的切片端口时，直接按所属对象配对，不能把所有端口合并后分配给所有端点。

[静态检查器](../triage/endpoint_query.py)只识别有限的对象构造、简单过滤和数组投影，核对实际返回键和字段类型。字符串中的文字、变量重绑定、任意函数、重复别名或不支持的变换不会靠关键词命中。两个不同位置都存在可能遍历空端口的必选操作时，放弃唯一位置归因。即使只有一处端口遍历，端点或地址本身也可能先触发空值错误。上表计入的两次只是提示检查端口写法，其中一次无法排除其他位置，详见[重试时序和空值对照](ENDPOINT_RETRIES.md#同样的遍历错误可能来源不同)。只保留当时可见且与归档逐项配对的正文。诊断文件不复制表达式、资源标识、实际地址或端口号。

## 固定输入的反事实验证

[实验脚本](../scripts/endpoint_controls.py)内置两张切片、四个端点。IPv4 和 IPv6 切片有不同的端口集合，每个切片都有就绪和未就绪的端点。按每个端点对应的地址数组、端口号数组和就绪布尔值核对。表达式和对象都是固定的合成样例，禁止把轨迹文本传给解释器。

| 地址读取 | 端口读取 | 同一输入下的结果 |
| --- | --- | --- |
| 字符串后取 .ip | 端点下的可选迭代 | jq 报字符串索引错误 |
| 直接读取地址 | 端点下的可选迭代 | 4 行都有地址和就绪值，端口匹配 0 行 |
| 字符串后取 .ip | 所属切片 | jq 报字符串索引错误 |
| 直接读取地址 | 所属切片 | 4 行全部字段匹配 |

共 8 组、18 个实验条件。另有直接地址流、对象内两种地址迭代、三种端口访问和核心 v1 Endpoints 对照。核心 v1 的对照去掉 .ip 后返回值类型改变。该实验只检验查询在固定输入上的语义，未重建当时的集群，不能量化模型纠错后的诊断准确率或费用变化。

[消息提示回放](ENDPOINT_FEEDBACK.md)检验哪些问题能在本次回包时提醒 HolmesGPT，并统计额外携带的字节数。

## 本地复现

前两条 Python 命令只需要本地 FL 文件和标准库。最后一条可选，使用本地已准备好的 [jq 1.8.1](https://github.com/jqlang/jq/releases/tag/jq-1.8.1) Windows 或 Linux AMD64 文件。脚本会核对固定大小、[SHA-256 清单](https://github.com/jqlang/jq/releases/download/jq-1.8.1/sha256sum.txt)对应的摘要和版本，执行已验证的临时副本。不会自动下载安装。

~~~powershell
$run = Join-Path $env:TEMP ("endpoint-review-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $run | Out-Null
python -I -S scripts/endpoint_review.py --out "$run/observed.json"
python scripts/trajectory_review.py results/holmes_batch/v4-learn-S0 --out "$run/review"
Get-Content -Encoding UTF8 "$run/review/local/endpoints.md"
python -I -S scripts/endpoint_controls.py --jq ./jq-windows-amd64.exe --out "$run/synthetic.json"
~~~

在 Linux 上可将 --jq 参数改为本地 jq-linux-amd64 文件路径。汇总文件只列固定学习批次的轮次、调用编号、分类和计数。复核目录里的 local/endpoints.md 和每张票下的 endpoints.json 只供本地查看。没有改动匿名复核包、评分或 HolmesGPT 的实时工具请求。
