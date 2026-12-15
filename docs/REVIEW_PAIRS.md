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
