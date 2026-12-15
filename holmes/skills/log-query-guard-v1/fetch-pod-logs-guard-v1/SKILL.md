---
name: fetch-pod-logs-guard-v1
description: 需要用 fetch_pod_logs 排查或遇到日志查询为空、报错时读取。无筛选时 filter 和 exclude_filter 用 JSON null 或省略。"null" 只用于有意匹配或排除该文本。时间字段也不能填 "null"。
---

仅在需要 Pod 日志时使用。先确认命名空间、Pod 全名和目标时间窗。以下示例读最近 300 秒，最多 40 条，按实际目标替换。

```json
{"namespace":"example","pod_name":"example-pod","start_time":"-300","end_time":null,"filter":null,"exclude_filter":null,"limit":40}
```

- 无筛选时用上例的空值。若工具只允许字符串，省略未使用的可选字段。用户明确要查或排除文本 `null` 时，保留对应的 `"null"` 字符串。意图不明时保留条件并说明局限。
- `start_time` 可写相对结束时间的负秒数字符串。固定时段用两个 RFC3339 时间。查到当前时刻用 `end_time: null` 或省略。
- 收到 `no_data` 或错误，先看实际参数、筛选前条数、匹配和排除条数。无匹配或查询失败都不能证明 Pod 没有日志。
- 同轮并发查询看不到彼此的结果。仅在看到返回并确认误填后，下一轮只修正误填字段，保留其余参数，重查一次。相对时间窗会移动，重查有结果也不能证明上次为空的唯一原因。仍无证据就保留不确定性。
