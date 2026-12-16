# 缩短日志时保留每一行

[截取预览](LOG_PREVIEW.md)可能隐藏慢请求。这里尝试在同一页反复出现相同字段时只写一次字段名，用数组保存每一行的值。默认保留重要记录的字段名。当前只离线评估，未改变排障工具、复核输入、历史得分或部署配置。

## 在 FL 日志上能省多少

逐条核对 24 份学习轨迹的 546 个日志工具返回。416 个能核对完整正文，其中包括未转换的页面。其余 130 个按原大小计入。转换后的每一页都按原顺序重建，连同头部和查询说明一起比对。对不兼容的文本、不同键顺序、非标准空格、转义、空行和重复行都不做猜测。

全部日志消息共 4,017,948 字节。用同一份[公开分词器](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/tree/60d8d70770c6776ff598c94bb586a859a38244f1)逐条计量，首次合计 1,435,873 个参考 token。按原历史再次进入请求的次数加权，合计 16,264,544 个参考 token。两列的分母只包含日志工具消息。

| 方案 | 变短的消息 | 首次少用 | 随历史累计少用 | 少用字节 | 重要记录改用数组 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 全部可转换行 | 255 | 222,946（15.53%） | 2,491,587（15.32%） | 808,452 | 2,121 |
| 保留重要记录字段名 | 227 | 143,502（9.99%） | 1,624,823（9.99%） | 522,549 | 0 |

保留字段名的方案中，另有两页字节缩短但参考 token 增加，所以退回原文。重要记录覆盖 1,363 条至少 180 ms 的完成行、628 条指定信号、153 对同页同请求的错误与 5xx 完成记录。类别可能重叠。后一方案的这些记录仍能直接看到键名与值。两种方案都保留完整行和所有字段值。

[缓存费用敏感性分析](CACHE_SENSITIVITY.md)给出了已知命中总量但未知各条消息命中位置时的条件上下界。**不能把 9.99% 换算成费用降幅。** 实际历史模型版本无法由这些记录精确确定。本实验不计消息模板、生成内容变化或新一轮补查。历史大部分输入已命中缓存，需要对照[用量拆解](TRAJECTORY_COST.md)及实际请求的 usage 字段。[计量说明](https://api-docs.deepseek.com/quick_start/token_usage/)可供核对。

## 复现

仓库根目录运行，需要本地 24 份 FL 数据。第一条命令只用 Python 3.11 或以上和标准库，按字节判断是否采用转换。

~~~powershell
$here = Join-Path $env:TEMP ("log-layout-" + [guid]::NewGuid())
python -I -S scripts/log_table_eval.py --out "$here/bytes"
python -m pytest tests/test_log_table.py tests/test_log_reading_trial.py
~~~

可选的参考计量需要单独下载固定数据文件并安装分词器。下面只取公开词表文件和二进制包，无需模型权重或 API 密钥。脚本加载前核对文件长度、SHA-256 和库版本。运行时不联网。

~~~powershell
$url = "https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/resolve/60d8d70770c6776ff598c94bb586a859a38244f1/tokenizer.json"
Invoke-WebRequest -Uri $url -OutFile "$here/tokenizer.json"
if ((Get-FileHash "$here/tokenizer.json").Hash -ne "8f9f37ca37fdc4f5fd36d5cf4d3b0e8392edb4e894fd10cc0d70b4957c8633cf") { throw "tokenizer mismatch" }
python -m venv "$here/env"
$python = "$here/env/Scripts/python.exe"
& $python -m pip install --only-binary=:all: --no-deps tokenizers==0.22.2
& $python -I scripts/log_table_eval.py --out "$here/count" --tokenizer "$here/tokenizer.json"
Get-Content -Encoding UTF8 "$here/count/report.md"
~~~

[转换器](../triage/log_table.py)每页最多处理 1 MiB。只有字段名与顺序、JSON 空格格式一致的记录出现至少三次，而且原行能按同一格式精确重建，才会尝试合并。其他行按原文保留。含表头及说明的整页变短并且逐字节还原成功后才采用。解码只用于程序自身生成的页面。[汇总程序](../scripts/log_table_eval.py)只写计数和学习记录编号，不保存日志正文。转换本身保留原值，不提供脱敏。

## 更短的表格是否容易读错

选定六页可见前端日志，共 260 行。每页独立重编号，只给出请求代号、方法和路径类别、消息类别、状态、耗时。去掉错误原文、时间、商品编号、会话和其他字段。每位读者看到相同顺序的六页，每种格式各两页。每一页在三位读者间轮换三种格式，别名保持不变。

三次独立上下文的 Codex 盲读，每次只提供一个任务文件的路径，要求只读该文件、不运行统计代码。每页检查完成数、慢请求数、5xx 数、配对数、最大耗时的请求与耗时、慢成功结账数、结账最大耗时、慢商品页数。按程序从投影后的记录计算的值逐项核对。三份作答相同。

| 展示方式 | 实际转换页 | 完全正确页 | 正确字段 |
| --- | ---: | ---: | ---: |
| 逐行 JSON | 0/6 | 6/6 | 54/54 |
| 全部可转换行 | 6/6 | 6/6 | 54/54 |
| 保留重要记录字段名 | 4/6 | 6/6 | 54/54 |

这组读数题偏容易，两个保留字段名的页面直接沿用原文。六页为定向选择，字段间也有关联。读者共用模型和机器，文件读取约束由指令提供，未设置操作系统隔离。不能据此推断真实 DeepSeek 诊断、长历史中的错误率、各方案等效或账单变化。

~~~powershell
python -I -S scripts/log_reading_trial.py stage "$here/read"
# 每次只把一个 reader-N.txt 交给独立读者。local/plan.json 含对照信息，在本地保留。
# 三份原始 JSON 回答分别存为 reader-1.json、reader-2.json、reader-3.json。
python -I -S scripts/log_reading_trial.py score "$here/read"
~~~

[出题与核对](../scripts/log_reading_trial.py)使用固定抽样清单和种子，拒绝重复完成标识、并列最大值或缺少请求代号的事件。只向读者给出白名单字段。评分区分布尔值与整数，漏页、缺项或重复 JSON 键均不补齐。
