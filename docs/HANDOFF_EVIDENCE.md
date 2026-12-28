# 接班前先检查两页里有没有依据

## 第四十四轮提案 v1

[第 40 轮](HARNESS_TRANSFER.md#第四十轮结果)给了前端和推荐日志，原本正确的 FL09-r1 只有 1/12 次保留目录配置项。原稿的配置字段和启动日志能否在原始回包中找到，会改变应当补材料还是要求重新判断的选择。先测找回证据，暂不重新判案。

- 只读 8 份结构可读的原稿，FL05 三份、FL06 两份、FL09 三份。既有 [V4 学习记录](V4.md)的主因方向已知，不能反推错误主因也会从相同选页获益。按[结账源码](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/checkoutservice/main.go)核对支付配置与实际通信故障，按 [Kubernetes 调试说明](https://kubernetes.io/docs/tasks/debug/debug-application/debug-service/)区分 Service 选择器与实际后端，按[启动信息](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/productcatalogservice/server.go)和[目录 RPC](https://github.com/GoogleCloudPlatform/microservices-demo/blob/cd1cb59f6fce3e2ccf08be7cea743e3784932d73/src/productcatalogservice/product_catalog.go)区分延迟配置与实际启用。FL09 保留原稿写 config 和 V4 按内容认 app 的差别。
- 只索引同一调查中原作者可见的成功 Kubernetes 查询和日志。剥离工具回显与调用头，不提供评分，保留来源类别、对象、发出号、回包可见轮次。每页正文最多 12,000 字，超长各取首尾 6,000 字，中间断开，禁止跨缺口拼句。按回包可见顺序取首个相同可见正文。四组同上限两页，不补查集群。
- A 最早两页。B 最早前端日志和最早另一服务日志。C 以首项主因的对象、机制说明和所列证据为查询，用 [BEIR](https://arxiv.org/abs/2104.08663)的词法基线 BM25 取前二。D 同首选，次选优先另一类非零匹配页。来源只分日志与 Kubernetes 资源查询。B、D 不足时分别按 A、C 补齐。文本统一折叠英文大小写，连续英文字母和数字、下划线各组成词，中文按相邻两字，单字保留，查询词去重。k1 为 1.2，b 为 0.75，正 IDF 采用 log(1+(N−df+0.5)/(df+0.5))。同分按首见。不得使用题号、真值、特定变量或工具参数做词项加权。
- 参考 [ALCE](https://arxiv.org/abs/2305.14627)区分材料与结论。选择前固定评分要素。FL05 查 checkout 的实际支付地址和对应拨号或支付失败，FL06 查 shipping Service 的选择器和不相符的 Pod 标签或实际后端，FL09 查目录服务延迟配置和启动时明确启用及数值。先对打乱的候选页独立标要素，不看检索组别、原稿或判分。记录直接偏差和运行后果，同页可有两项。标注抽取可用按要素查找的行作索引，必须回读原页。仅有日志查询参数或别的服务提及名字不认。
- 一审从单例补两页改为同预算对照。二审将两项凑齐与能够绑定分开。仅当同页明确关联，或两页有可核对的相同 Pod、版本、服务路由和生效范围时，才计严格成对；缺版本、时间或对象线索时单报两项出现。分别列每类得失和穷举两页能达到的上限。主比 C 与 B，另看 D 与 C。只有至少两题出现严格成对净增、逐稿均无回退，才另拟交班实测。未达到则查截断或档案缺证，禁止按已知答案调权重后重报。零新实验模型调用，不动 FT，不改线上流程。可以执行。
