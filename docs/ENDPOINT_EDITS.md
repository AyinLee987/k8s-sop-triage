# 从 EndpointSlice 错误生成下一步候选动作

先看 FL05-r2 的第 14 次调用。端点内取到的是空端口数组，但 12 个切片都在各自的上一层列出了端口号。这时如果需要的是每个端点适用的端口号列表，就能在同一回包的副本中重建 12 条记录。无需新增查询。若原意是比较两层是否存在该字段，原始空值仍有意义，所以保留原始回包。

## 每次看到结果时能做什么

在 [31 次已核对的查询](ENDPOINT_QUERIES.md)里，19 处有复核依据。候选动作只依赖同一次请求和回包，完整轨迹用于校验记录归属。程序生成候选以后才拿后续调用来核对，不参考评分、诊断文字或后续表达式选取修改。

| 下一步 | 数量 | 依据 |
| --- | ---: | --- |
| 生成查询改稿 | 16 | 删除错误的 .ip 有 7 次，改从所属切片取端口有 11 次，其中 2 次同时改两处 |
| 复用回包 | 1 | 同一对象给出了全部所需的端口号 |
| 核对就绪语义 | 1 | 地址列表命名为 ready，未确认筛选意图 |
| 暂不修改 | 1 | 虽然写法可疑，空结果中看不到取字段失败的证据 |

只有 FL05-r1 第 30 次的候选与后来第 31 次的表达式完全相同。它去掉了地址字符串后的 .ip。返回了地址，仍没有按就绪状态筛选。共两份地址改稿保留了这项警告。

[查询改稿器](../triage/endpoint_repair.py)仅处理核对过的 discovery.k8s.io/v1 EndpointSlice。只改 jq_expr 内明确的访问路径，保留命名空间、选择器、已有过滤条件、输出别名和原来的结果包装。字符串中的 .ip、.ports 或括号都不能变成修改目标。无法识别的转换、作用域或重绑定不改。不会重写核心 v1 Endpoints。

下面用合成查询演示两处同时修改。原查询先报字符串索引错误。如果只去掉 .ip，端口会悄悄返回空数组。

~~~jq
.items[] | {members: [.endpoints[] | {a: [.addresses[].ip], p: [.ports[]? | .port]}]}
~~~

候选在进入端点之前绑定当前切片。6 份含端口数组投影的改稿都保留缺失值和显式空数组的区别。没有端口键或取值为 null 时返回 null，显式空列表返回 []。

~~~jq
.items[] | . as $slice | {
  members: [.endpoints[] | {
    a: [.addresses[]],
    p: if $slice.ports == null then null else [$slice.ports[]? | .port] end
  }]
}
~~~

重建副本只适用于逐端点读取数字端口号的已知投影。每个含端点的切片必须独立给出完整的数字端口号列表。不能从相邻切片借用，也不能靠数字推断名称和协议。任意一处不满足，就不输出局部拼凑的重建结果。该副本仅表示这些端点适用的切片端口，不能作为新观察写回证据。

## 如何复验

~~~powershell
$run = Join-Path $env:TEMP ("endpoint-edits-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $run | Out-Null
python -I -S scripts/endpoint_review.py --repairs --out "$run/edits.json"
python scripts/trajectory_review.py results/holmes_batch/v4-learn-S0 --out "$run/review"
Get-Content -Encoding UTF8 "$run/review/local/endpoint_edits.md"
python -I -S scripts/endpoint_repair_controls.py --jq ./jq-windows-amd64.exe --out "$run/synthetic.json"
~~~

前两条 Python 命令只读学习记录。参数副本或重建结果仅存在本地内存中，导出只列固定动作、计数、可见轮次和事后匹配编号。没有把改稿传给集群、外部模型或 jq，也未添加到匿名复核包。实时 [EndpointSlice 提示实验](ENDPOINT_FEEDBACK.md)仍只给出固定建议。

最后一条命令仅运行[内置合成样例](../scripts/endpoint_repair_controls.py)，使用经核对的 [jq 1.8.1](https://github.com/jqlang/jq/releases/tag/jq-1.8.1)。Linux 改用对应的 jq-linux-amd64。28 个模板各使用两种输入次序，包含需要排除的切片、两种地址族、就绪和未就绪端点以及缺键、null 和空列表。

原式中 40 次字符串取字段失败，4 次遍历空值失败，8 次成功却漏掉端口。52 次候选按独立构造的预期逐项匹配，另外 4 次正确查询保留原样。共核对改稿后的 260 条切片投影、308 条嵌套端点输出。相同模板重复测试不同顺序，这些数量不能当作独立真实事故。没有评估真实诊断成功率的变化。
