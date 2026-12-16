# 本地盲评和配对比较

要回答的问题是同一份调查经过复核后，有多少次从错变对，又有多少次从对变错。`compare_grades.py` 比较不同判分人对同一批报告的一致性。`review_pairs.py` 则固定原调查，把不同复核方案分别与原报告配对。程序只汇总独立判分，不调用模型、不连接集群、不修改已有评分。

## 合成演练

在仓库根目录运行 `python -m pytest tests/test_review_pairs.py`。测试从合成的工具调用和结论开始，经过真实的匿名导出、回复合并、盲评表生成与统计。无需现成记录或判分文件。

其中一例共 6 题 7 遍。针对性复核有 2 份改动、2 份原样保留、1 份未回复、1 份弃权、1 份仅记录。可比较的 4 份里有 1 份未判。剩余 3 对中，1 份改对、2 份保持通过。所有方案共同判全的只有 2 题，一题跑了两遍，另一题跑了一遍。原报告按题等权为 (1/2 + 1/1) / 2 = 75%，如果直接合并三遍就会得到 2/3。例中的判分由测试预置，只验证统计逻辑。

## 生成本地评审表

沿用 [轨迹复核的匿名批次](TRAJECTORY_REVIEW.md)。需要同一次准备生成的 `local/index.json`、各票号下的 `candidate.json` 与 `packets`。每个外部方案使用一次独立合并的输出目录，不能直接拿原始回复充当合并结果。脚本校验对应票号的匿名包摘要 `packet_digest`。缺少此字段的旧候选需要重新生成。

~~~powershell
python scripts/review_pairs.py prepare "$batch" --source "$src" --out "$sheet" `
  --reconciled general="$generalResults" --reconciled targeted="$targetedResults" `
  --receipts targeted="$targetedReceipts"
~~~

`$batch` 是批次根目录，`$src` 为最初生成它的单文件或目录，`$sheet` 为新目录。每个 `名称=目录` 可按需要提供。规则复核 `baseline` 自动包含。若一组完全没有收到回复，可给出明确的空目录。回复目录部分丢失而汇总不符时拒绝统计。指定同源文件时按索引逐个核对原记录与匿名包的摘要，只接受 FL 运行文件、incident.json 或 trace.json。

提供 `--source` 时还会重新执行规则基线，若保留了 `baseline.json` 也核对其内容。外部候选的每处修改必须对应唯一一条允许的发现，仍可只选其中一部分或保留原答。程序从原记录和这些决定重建完整候选，连同盲评时隐藏的字段逐项核对，通过后才生成评审表。这可以检出合并后的额外改写，不能证明外部评审人的身份，或其原始意图。

| 生成文件 | 使用人和范围 |
|---|---|
| reports.json | 可信本地盲评人。每份报告只有随机题号、随机答卷号和统一筛选的结论字段 |
| grades.json | 同一位盲评人填写。按答卷号填写 true、false 或 null，保留 batch 原值 |
| private.json | 仅本地协调人使用。原题、票号、答卷号、方案、工具定位候选和摘要映射 |
| first-errors.json | 独立轨迹标注人按票号填写。不要给标注人看工具定位候选、修改动作或最终判分 |

随机题号便于把预先确定的评分依据按题对应。协调人只给盲评人需要的依据，隐藏遍数、方案和前后对应关系。原题与随机题号的映射在 private.json 的 questions 内。各方案均只展示 root_causes、not_causes 的主要文字和分类字段及 unexplained 中的文字。不会带出工具调用表、原始提示、评分、evidence_calls、observed_pod_limits 或 next_check。结论原文本身仍可能包含敏感片段，措辞也可能透露复核痕迹。不能保证完全盲法，仅供可信本地评审，禁止直接发给远端复核机。如果既定评分需要完整报告正文，还需另行按同一口径盲评。

省略 `--source` 时不读取原轨迹，也不生成 reports.json。该模式只适合已有外部盲评流程能按本地映射对应答卷的情况，无法独立核对原件或比较原件的展示文本。正式比较建议提供同源文件。

## 汇总

~~~powershell
python scripts/review_pairs.py score "$sheet" --grades "$sheet/grades.json" `
  --first-errors "$sheet/first-errors.json" --out "$result"
~~~

`$result` 必须是新目录。可以省略首错标注。填表示意如下，实际使用请直接填写生成的编号，不要更换批次摘要。

~~~json
{"batch":"原摘要","grades":{"随机答卷号甲":false,"随机答卷号乙":true,"随机答卷号丙":null}}
~~~

- summary.json 按方案和题号统计。pairs.json 可逐票核查。显式保留原答时，同一份答卷只判一次，不会凭两次分歧制造增益。提供原件时，同一遍里展示内容完全相同的报告共享答卷号。proposed 统计提出修改的次数，changed 统计可见报告发生变化的次数。
- changed、unchanged、missing、abstain、record_only 五项互斥。no_reply 从所有记录独立统计，可能包含已弃权又未收到回复的记录。判分缺任意一侧的可比较项目算 unjudged。未判、未回复、弃权和仅记录均不会填入通过数。
- 只有两侧都有判断的 paired 才进入 fixed、regressed、kept_pass、kept_fail。before_pass 和 after_pass 都是这个配对子集的通过次数。不同方案的配对数可能不同，不能直接相减。
- 只有本批次内所有遍次在所有方案中都得到配对判断的题才进入 complete_questions。先算每题通过率，再对这些题等权取均值，报告 before_question_mean 和 after_question_mean，另列各侧全部遍次均通过的题数。没有完整题时返回 null。缺整题或整遍的源文件不在索引中，程序无法还原原计划。样本选择偏差仍然存在。
- `--receipts` 指向对应复核机的回复目录旁的 `*-receipts`。requests_reserved 按 model_requested 为真的预登记计数，包含可能超时且没有回复的调用。缺凭条的外部项目计入 requests_unknown，不能把未知当免费。规则基线本地执行。凭条不等于实际 API 请求数、token 或金额。

## 可选首错标注

~~~json
{"batch":"原摘要","first_errors":{"票号甲":{"kind":"tool","turns":[2,4]},"票号乙":{"kind":"report","turns":[8,8]},"票号丙":{"kind":"none"},"票号丁":null}}
~~~

turns 使用从 1 开始的模型决策轮闭区间。tool 表示可确认的首次工具使用错误，decision 表示调查决策问题，report 表示最终归因错误。none 表示标注人明确未发现错误，null 或缺项表示未判。必须独立标注，不能把工具提示直接填成真值。

localization.json 只比较 tool 标注与最早的日志参数可疑轮次。保留同轮并发候选，不按调用序号判先后。重试对照指回原请求，visible_from 单列对照证据最早可见轮次。报告引用的早期工具调用不自动视为首错。命中区间时距离为 0，否则按与最近端点相差的轮数计算。comparable 和 mean_distance 仅覆盖有工具标注且存在候选的记录。无候选、整条弃权及明确无错却出现提示分别列出。轮次重合无法证明定位到了同一调用，更不能证明改动该调用能挽回结论。

## 在同一批标注上比较两种定位方法

加入 `--tool-evidence` 可将原来的日志规则和[有请求与回包支持的工具问题](TOOL_LOCALIZATION.md)一起评估。此选项需要 `--source` 核对最初的调查。匿名包缺少核验回显和诊断所需的内容。省略选项时仍创建版本 1 的表格，保持原有输出。版本 2 的新增字段只存在 `private.json` 里，判分人、首错标注人均不应看到它。每次准备都会生成独立批次，请保留表内原摘要。

~~~powershell
python scripts/review_pairs.py prepare "$batch" --source "$src" --tool-evidence --out "$sheet"
python scripts/review_pairs.py score "$sheet" --grades "$sheet/grades.json" --first-errors "$sheet/first-errors.json" --out "$result"
~~~

两条命令之间由可信的本地标注人独立填表。只评价定位时可保留全空的 grades.json。首次工具错误在第 2 轮，能确认是归档中的 #3 和 #4 时，可在 first-errors.json 中把对应票号的 null 改为以下内容。

~~~json
{"kind":"tool","turns":[2,2],"calls":[3,4]}
~~~

编号从 1 开始，按原始 `tool_calls` 数组的位置编号。核对的是每个请求的发出轮次。回包出现顺序、数组顺序均不能用于判断同一轮中谁先错。只能确认大概轮次时去掉 `calls`，不参与调用级统计。填写时每个编号都应唯一且落在标注区间内。轮次和调用标签都不会参与最终报告的对错判定。

| 本地结果 | 读法 |
| --- | --- |
| localization.json | 原日志规则。重试只为先前的请求提供证据 |
| tool-localization.json | 新规则。`suspects` 保留同一最早发出轮次的所有候选。`first_visible` 另列最早能看到证据的调用，不参与评分 |
| localization-comparison.json | 只看两边都可评的独立标注。每项按共同样本 `eligible` 列出两者都有、仅旧、仅新、两者皆无四种情况。有资格却没给候选算未命中。`flags_on_none` 统计在明确无错的样本上给出候选，数值越小越好 |

两张单独的统计表都有 `call_metrics`。带调用标注的记录数 `labeled` 等于弃权 `blocked`、无候选 `missed` 和可比较 `compared` 三者之和。可比较记录中另列预测有并列项的次数 `tied`。例如预测 #3 和 #4 而标注只有 #4，轮次命中，调用有交集 `overlap`，调用集合完全一致 `exact` 记为未命中。若同轮真正出错的是 #5，两项调用指标都不命中。

不要把不同分母的命中数直接相减。举例来说，某次调查只因压缩历史让新规则弃权，旧规则仍有候选。这次调查在各自的统计表里分别列示，不能进两者共用的比较表。没有独立标注时，共同比较的样本数为 0，不能得出哪套规则更准确。

## 本地首错标注页

[标注页生成器](../scripts/label_tools.py)使用上一节生成的版本 2 评审表。运行时保留私有映射 private.json 和一份未填写的 first-errors.json，逐个核对源文件摘要。用以下命令生成新页面，供**另一位可信的本地标注人**使用。

~~~powershell
python -I -S scripts/label_tools.py "$sheet" --source "$src" --out .\first-errors.html
~~~

1. 只交付生成的页面。含有可疑步骤的复核包、原题与遍次对应、候选修订、评分和定位结果均留在协调人处。标注页内有批次摘要和随机票号，可与其他材料关联，仍应按本地评审资料保管。
2. 直接在浏览器里打开，按调查和轮次回看。初始展示至最后一轮，向前拖动滑块只显示当时已发出的请求。尚未可见的回包不展示结果。完整的工具摘要仍在文件内，逐轮显示只用于回看，不能用于防止读取后续信息的在线评测。
3. 可以同选多个调用，也可只标工具问题的发出轮次区间。输入范围必须包含全部已选调用。切换记录会保留当前判断。资料不足请保留未判。页面没有完整的诊断或推理正文，判断决策错误、归因错误或明确无错之前，还需在独立证据中核实。
4. 下载标注后用同一个页面继续。页面不联网，关闭前未下载的进度会丢失。载入只支持本页原格式的下载文件，批次错误、标注越界、重复编号或重复字段都会被拒绝。协调人保留原始空表，把下载文件的实际路径传给 `review_pairs.py score` 的 `--first-errors`。若只测定位，可同时传入空白的 grades.json。

### 标注人能看到什么

[独立读取器](../triage/blind_history.py)从请求和回包重建调用编号、发出轮次、可见轮次。仅显示固定工具名、参数是否可解码为对象、归档的外层状态。表格和 jq 查询还需回显、编号、正文和归档一致，才列出返回条数和标准错误输出是否有内容。没有使用定位器、建议动作、报告和评分选取要展示的调用。状态成功不意味着查询有效，标准错误输出非空也可能只是警告。

24 条 FL 学习调查的 475 轮和 898 次调用都能对齐。264 次表格和 jq 调用中，有 262 次满足显示返回条数的要求，另 2 次参数无法解码且无完整回显。缺少证据时不填零。相同数量和外层状态可能来自不同原因，匿名摘要无法代替完整证据。本页没有预填任何首错答案。

### 本地回归

~~~powershell
python -m pytest -q tests/test_blind_history.py tests/test_label_tools.py tests/test_review_pairs.py tests/test_review_tool_localization.py
~~~

## 让局部文字修订参加同一轮盲评

例如原报告写「实测中位 221ms」，[文字修订](TRAJECTORY_DRAFT.md)指出原文列出的 23 笔样本中位数为 226 毫秒。原来的精简视图没有展示根因项的 `explains`，在这种视图上比较将看不见差异。要单独测这一类改稿，请准备一个新批次。

~~~powershell
python -I -S scripts/review_pairs.py prepare "$batch" --source "$src" --wording --out "$sheet"
~~~

需要同时评估工具定位时可加 `--tool-evidence`。若同一批次使用了私有监控样本，还需用 `--sample-dir` 指向原样本目录。程序会重新核对原件、完整批次、预览依据及已登记的监控冲突。缺少预览或使用另一份样本导致无法复现改动时，不生成表格。传入本地预览成品不能绕过这些检查。

- 开启 `--wording` 后，所有方案和原报告都追加字符串类型的 `root_causes[].explains` 和顶层 `explanation`，原有 `not_causes[].why` 继续保留。不要把精简批次上的旧标注挪到展开后的批次。自由文本可能含敏感信息或暗示报告来源，只能交给可信本地评审。
- 新的 `wording` 方案从原答独立派生。仅在盲评副本里替换重新核验的文字，不叠加规则基线或外部复核的决定。它不会改变任何根因的对象、角色、机制或置信度，也不改变原轨迹的审阅权限。无结构性提示的报告也可能有文字建议。原来弃权或仅记录的调查继续跳过。
- 每次调查内可见内容相同时共用答卷号，避免重复评分。没有文字变动时沿用原答。新方案不发出模型请求。沿用本页的评分命令，分别看 `fixed` 和 `regressed`，并核实它们的共同分母。不启用此选项的旧批次保持原格式。

24 次学习调查中，原报告可读 20 份。6 份有文字改动，其中 4 份在根因解释里，2 份在排除理由里。其余 14 份复用原答，4 份弃权。只含规则基线与文字修订时，总计 26 个盲评答卷号。已逐字段核对这 6 份改动，尚无独立判分，因此无法判断改对或改错了多少份。
