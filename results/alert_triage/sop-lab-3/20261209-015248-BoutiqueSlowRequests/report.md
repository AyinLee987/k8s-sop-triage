# 告警排障 20261209-015248-BoutiqueSlowRequests

- 集群：sop-lab-3，命名空间 boutique
- 告警：
  - BoutiqueSlowRequests（2026-12-09 01:52:18 UTC 开始）：Online Boutique 的页面变慢了。最近 2 分钟前端处理的用户请求里，44.57% 超过 180 毫秒（这个系统正常时没有请求超过 180 毫秒）。
- 排查前 150 秒的用户侧情况：最近 165 秒前端处理了 300 个请求：205 个超过 180 毫秒（占 68.3%；这个系统正常时没有请求超过 180 毫秒），中位数 362 毫秒，90 分位 1699 毫秒，99 分位 19205 毫秒；返回 500 的请求 10 个；下单请求耗时中位数 1692 毫秒（正常时约 10 到 20 毫秒）；下单 10 次，失败 0 次。
- 排查：2026-12-09T01:53:03Z 开始，用时 476 秒，工具调用 36 次，token 1,891,718（约 0.397 元）

## 结论

| 角色 | 对象 | 机制 | 原因 | 把握 |
| --- | --- | --- | --- | --- |
| primary | boutique/deployment/recommendationservice (pod recommendationservice-8bcfb78fd-l8wtf, rev 17, 01:50:38) | app | ListRecommendations 每次调用从毫秒级变成约 1.0–1.4 s（进程在等待而非 CPU 不足：5m/200m，限流 0–1%，无重启、启动日志干净）。凡调用它的页面（product、cart、下单确认页）整体被抬高约 1.1–1.3 s，不调用它的接口（/、POST /cart、setCurrency）明显低一档。 | high |
| secondary | boutique/deployment/frontend (pod frontend-579f55984f-qsq5m, rev 22, 01:50:26) | cpu | 滚动更新把 CPU limit 200m→25m、request 100m→25m。25m = 每个 100 ms 周期只有 2.5 ms 配额，前端进程每次 CPU 突发都撞周期边界，实测 13m/25m、被限流周期 20%（81/409，45 s 窗口；启动以来 20%），给每个响应加约 200–300 ms 固定底座。 | high |
| secondary | boutique/deployment/cartservice (pod cartservice-7b9984dc9b-dmr28, rev 28, 01:50:47) | config | 单副本滚动更新（同时新增 log-shipper sidecar）使 Pod IP 变化，01:51:07–01:51:30 约 20 s 内前端无法与 cartservice 建立连接（dial ClusterIP 10.96.137.209:7070 i/o timeout），期间所有取购物车的页面直接 500。 | high |

未解释的症状：
- checkoutservice 自身 PlaceOrder 内部耗时在 0.15–1.08 s 之间大幅波动（01:52:18–01:54:22 十次下单：426/425/435/385/153/870/941/215/537/1083 ms，均含 cart.GetCart+GetProduct×N+Convert×N，到 shipping.GetQuote 为止）；这些下游在其它调用方视角都是毫秒级，现有权限下无法逐调用定位。
- recommendationservice 处理一次 ListRecommendations 约 1.0–1.4 s 时究竟在等什么（是进程内等待，还是它到 productcatalogservice 的 gRPC 连接按约 1 s 退避重连）——看不到 rec 侧对其下游调用的逐次耗时。
- 告警聚合口径与实测的差异：告警称 165 s 内 300 个请求中位 362 ms，而 01:51:40–01:53:20 的抽样里约 60% 请求是 1.26–1.77 s 的产品页，按此构成中位应接近 1.5 s；两者统计样本构成不同，无法用现有数据对齐。

## Agent 的完整回答

## 我使用了哪些技能

I found a skill named **boutique-triage-overview** and **boutique-frontend** and used them to troubleshoot:

1. ✅ *权限与证据边界* — 只读，仅用 Pod/日志/事件/Deployment/RS/Service/EndpointSlice/ConfigMap 与 `boutique_pod_metrics`；节点与容器内执行不可用
2. ✅ *固定用户症状* — 入口是 frontend，按 `boutique-frontend` 第 1–5 步走
3. ✅ *frontend Deployment/RS/Pod/事件* — 发现 01:50:26 新 revision 22（CPU limit 200m→25m）
4. ✅ *Service/EndpointSlice* — frontend/cartservice/recommendation 均有 1 个 ready endpoint（cartservice ClusterIP=10.96.137.209）
5. ✅ *frontend 日志按下游拆分* — 拿到每个接口耗时与 10–12 个 500 的真实错误串
6. ✅ *事件与探针* — checkoutservice/recommendationservice 各有一次启动期 readiness 失败，无重启、无 OOM
7. ✅ *按“什么时候跳下游”跳转* — 从 frontend 证据跳到 cartservice / recommendationservice / productcatalogservice / currencyservice 各自核对
8. ❌ *无法查节点、无法进容器、无历史曲线* — rec→productcatalog 单次调用耗时无法直接观测（见“未解释”）

---

# 第一步：发现（只陈述现象）

## 1. 各接口现在的耗时 / 错误率（frontend-579f55984f-qsq5m 自身日志 `http.resp.took_ms`，窗口 01:51:40–01:59:40）

| 接口 | 现在 | 健康基线 | 该接口调用的下游（次数） |
|---|---|---|---|
| `GET /product/<id>` | **1260–1765 ms**（全量，无快样本） | 毫秒级（loadgenerator min 7–14 ms） | productcatalog.GetProduct ×1、currency.GetSupportedCurrencies ×1、cart.GetCart ×1、currency.Convert ×1、**recommendation.ListRecommendations ×1**、ad.GetAds ×1 |
| `GET /cart` | **1241–2420 ms** | 毫秒级 | cart.GetCart ×1、productcatalog.GetProduct ×N(件数)、shipping.GetQuote ×1、currency ×N、**ListRecommendations ×1** |
| `POST /cart/checkout` | **1461–2399 ms**（下单中位 1692 ms 与告警一致） | 10–20 ms | checkoutservice.PlaceOrder ×1 →（GetCart、GetProduct×N、Convert×N、GetQuote、Charge、SendEmail、EmptyCart），返回后**前端再调 ListRecommendations ×1** |
| `GET /` | **217–508 ms** | <180 ms | ListProducts ×1、GetSupportedCurrencies ×1、GetCart ×1、Convert ×~10；**不调 recommendation** |
| `POST /cart` | **172–287 ms** | 毫秒级 | cart.AddItem ×1；**不调 recommendation** |
| `POST /setCurrency` | handler 内 **0 ms**，但客户端观测中位 **220 ms**（loadgenerator 聚合） | ~0–5 ms | **无下游调用** |
| `GET /_healthz` | 0 ms | 0 ms | — |

- 500 的请求：**10–12 个**，全部集中在 **01:51:27–01:51:30**，错误串一律是
  `could not retrieve cart: rpc error: code = Unavailable ... dial tcp 10.96.137.209:7070: i/o timeout`（10.96.137.209 = **cartservice ClusterIP**），这些请求 `took_ms` = 13750 / 15015 / 15391 / 15477 / 16782 / 16833 / 18147 / 18152 / 19205 / 19892 / 20019 ms。
- 另有 4 个 `setCurrency` 被记为失败（最长 19905 ms），但 handler 内耗时为 0。

## 2. Pod 层异常

| 对象 | 观察 |
|---|---|
| **frontend** `frontend-579f55984f-qsq5m`（01:50:26 新建，rev 22） | CPU limit **200m→25m**、request 100m→25m（对比 rev 21 模板）；实测 13 m / 25 m，**被限流周期 81/409 = 20%（45 s 窗口）/ 20%（启动以来）** |
| **recommendationservice** `…-8bcfb78fd-l8wtf`（01:50:38 新建，rev 17） | 模板与 rev 16 相同，仅新增 `RELEASE_TAG=2026.11.25-4`；CPU 5 m/200 m，**限流 0–1%**，无重启；启动日志干净（01:50:42 listening on 8080） |
| **cartservice** `…-7b9984dc9b-dmr28`（01:50:47 新建，rev 28） | **新增第二个容器 `log-shipper`**（loadgenerator 镜像，`python3 /opt/log-shipper/log_shipper.py`，挂载 Secret `ops-jobs`，limit 20m/64Mi）；server 容器 300m 与 rev 27 相同；Pod 级限流 **25–35%**；sidecar 每次 “batch flushed” 用 **823–1191 ms** |
| **checkoutservice**（01:50:45，rev 28） | CPU limit **200m→120m**、request 100m→120m；实测 1–2 m/120 m，限流 **0–1%**；01:50:47 一次启动期 readiness 失败（1 s 超时） |
| 01:50:45–01:51:09 事件 | cartservice/checkoutservice/frontend/recommendationservice 四个 RS 滚动：新 Pod 建、旧 Pod `Killing`。**cartservice 只有 1 副本**：新 Pod 01:50:48 启动、旧 Pod 01:51:09 才被删 |
| promo-feed-sync（loadgenerator 镜像作业） | 限流 **89–91%**（limit 20m），**网络收发 0/0**，CPU 1–2 m → 空转被配额卡住 |
| catalog-crawler / uptime-checker | CPU ~0 m，网络 0–0.6 包/s，空闲 |
| 全命名空间 | 无 OOMKilled、无 CrashLoop、restartCount 全为 0、无 Pending/镜像问题、无探针持续失败、EndpointSlice 全部 ready |
| 下游各自健康度实测 | currencyservice 转换 “Getting supported currencies…”→“conversion request successful” 间隔 **2 ms**，0% 限流；shippingservice GetQuote received→completed **40 µs**；paymentservice Charge invoked→processed **同毫秒**；productcatalogservice ListProducts 由前端首页间接体现为毫秒级，0% 限流；redis-cart BGSAVE 正常、0% 限流；adservice 收到 ad 请求后 1 ms 内前端即完成 |

## 3. 时间线

- 01:47:34 命名空间首批 Pod 启动
- **01:50:26–01:50:47**：frontend / recommendationservice / checkoutservice / cartservice 四个 Deployment 同时滚动（上述配置差异）
- **01:51:07–01:51:30**：frontend→cartservice **全部连接失败**（ClusterIP dial i/o timeout，单副本换 IP）
- 01:51:30 之后：错误停止，但所有页面开始变慢（上表数值持续到 01:59:40）
- 01:52:18 告警触发

---

# 第二步：诊断（逐条对账）

### A. 多出来的毫秒里，recommendationservice 占多少

用两条**不依赖 rec 日志配对**的测量：

1. **下单页**：`order placed`（checkout RPC 已返回）→ `request complete` 之间，前端只做 1 次 ListRecommendations + 渲染模板。5 次采样：
 01:52:20 → **1.30 s**；01:53:19 → **1.30 s**；01:58:10 → **1.29 s**；01:58:55 → **1.39 s**；01:59:07 → **1.35 s**；01:59:13 → **1.38 s**（同期 checkout RPC 本身只有 0.16–1.02 s）。
2. **product 页**：ad 调用永远发生在请求末尾（adservice 收到 ad 请求后 **1 ms** 前端就 complete），而 ad 到达时刻距请求开始约 1.2–1.4 s；请求内 rec 之前的部分（GetProduct+currencies+cart+Convert）与 `POST /cart`（1 个 RPC，172–287 ms）同一量级，约 0.1–0.2 s。即 **rec 段 ≈ 1.1–1.2 s**。

排除“这 1.3 s 是前端 CPU 卡住”的可能：前端 45 s 窗口内被限流周期 **81/409 = 20%**，即前端最多只能损失约 20% 的墙上时间 → 1.3 s 段里最多约 **260 ms** 能归给前端限流，剩下的 **≈1.0 s 只能花在等 rec 的响应上**。而 rec 自身 CPU 5 m/200 m、限流 0–1%，说明它在**等**而不是在算。

**份额**：product 页 ~1.5 s（超出基线 ~1.48 s）中 rec 约 **1.1 s ≈ 73%**；cart 页 ~1.6 s 中约 **1.1 s ≈ 65%**；下单 ~1.7–2.3 s 中 rec 约 **1.3 s ≈ 60–70%**。完全不调 rec 的 `/`(217–508 ms)、`POST /cart`(172–287 ms)、`setCurrency`(handler 0 ms) 明显低一档——这正是 rec 是主要增量来源的旁证。

### B. frontend 25m 限流解释了哪个量级

它解释“连 0 个下游调用的请求也慢”这一条：`setCurrency` handler 内 0 ms，但客户端中位 220 ms，说明延迟发生在 handler 之前（Go 进程拿不到 CPU）；`POST /cart` 1 个 RPC 却要 172–287 ms；`/` 12 个 RPC 只多 80 ms 左右却要 217–508 ms。上限 ~20%×1.5 s ≈ 300 ms。**份额**：所有请求的 **200–300 ms 固定底座（≈ `/` 的 60–70%，product 页的 ≈17%）**；它把每个接口都推到 180 ms 门槛之上，但解释不了剩下的 ~1.0 s（与 A 互不重叠）。

### C. 500 与 13.7–20 s 尾巴 = cartservice 换 Pod 的空窗

10–12 个 500 全部是 `dial tcp 10.96.137.209:7070 i/o timeout`（cartservice ClusterIP），并且**全部在 01:51:27–01:51:30 这一瞬间收到错误**；对应请求起始 01:51:07 前后，正是 cartservice 单副本滚动：新 Pod（含新加的 log-shipper sidecar）01:50:48 启动、旧 Pod 01:51:09 `Killing`，前端 → 旧 Pod 的既有 gRPC 连接/连接跟踪条目指向已消失的 Pod IP，重新拨号 15–20 s 才失败。01:51:30 之后 cart 调用恢复正常（`GET /cart` 200、cart 日志持续 `GetCartAsync called`）。**份额**：500 与 p99=19205 ms / max=20020 ms 这类 13.7–20 s 请求 **100%**，且它是**已结束**的瞬时事件，不是当前变慢的来源。

### D. 逐条核对

| 症状 | 解释 | 覆盖度 | 证据 |
|---|---|---|---|
| product 页 1.26–1.77 s | rec ~1.1 s + 前端 ~0.25 s + 其它 RPC ~0.1 s | ~100%（rec 73% / 前端 17% / 其它 7%） | order 页相位测量、ad 到达时刻、CPU 限流上限 |
| cart 页 1.24–2.42 s | 同上（件数多时再叠加 N 次 GetProduct/Convert） | ~90% | 同上 + `/` 与 `POST /cart` 对照 |
| 下单 1.46–2.40 s | rec 1.3 s + 前端 0.25 s + checkout RPC 0.16–1.0 s | ~80%（checkout 内部 0.15–1.08 s 自身未解释，见下） | 6 次 order placed→complete 相位 |
| `/` 217–508 ms、`POST /cart` 172–287 ms、`setCurrency` 客户端 220 ms | 前端 25m 限流（handler 前排队 + 每个 CPU 突发撞 100 ms 周期） | ~70% | 81/409 限流周期、13 m/25 m、setCurrency handler 0 ms |
| 10–12 个 500、13.7–20 s 尾巴 | cartservice 单副本滚动空窗 | 100% | 错误串 IP/端口、事件时刻、错误集中在 3 s 内 |
| checkout/recommendation 各 1 次 readiness 失败 | 启动期首探针（1 s 超时），之后持续 Ready | 与症状无关 | 事件时间 vs Pod Ready |
| promo-feed-sync 89–91% 限流 | 20m 配额下空转，收发 0 包 | 与症状无关 | 网络计数 0/0 |

### 结论（把握程度）

- **主因（high）**：`recommendationservice` 每次 ListRecommendations 现在要 ~1.0–1.4 s（健康时毫秒级），且正好在 01:50:38 该 Pod 重建后出现。它在**等**而不是 CPU 不足（5 m/200 m，0–1% 限流）。给出 60–73% 的超额延迟。
- **次因（high）**：`frontend` rev 22 把 CPU limit 降到 25m（200m→25m），前端 20% 调度周期被限流，给每个请求加约 200–300 ms 底座 —— 这解释“连 setCurrency 都超过 180 ms”，占约 17%（product 页）/ 60–70%（首页）。
- **次因（high，瞬时）**：`cartservice` rev 28 单副本滚动（同时加了 log-shipper sidecar）造成 01:51:07–01:51:30 约 20 s 不可达，导致全部 500 和 13.7–20 s 尾巴。
- **未解释**：checkoutservice 自身 PlaceOrder 内部耗时 0.15–1.08 s 的波动（其下游从别的调用方看都是毫秒级）；rec 内部到底在等什么（看不到 rec→productcatalog 的每次调用耗时）。

```json
{"root_causes": [{"object": "boutique/deployment/recommendationservice (pod recommendationservice-8bcfb78fd-l8wtf, rev 17, 01:50:38)", "role": "primary", "mechanism": "app", "cause": "ListRecommendations 每次调用从毫秒级变成约 1.0–1.4 s（进程在等待而非 CPU 不足：5m/200m，限流 0–1%，无重启、启动日志干净）。凡调用它的页面（product、cart、下单确认页）整体被抬高约 1.1–1.3 s，不调用它的接口（/、POST /cart、setCurrency）明显低一档。", "confidence": "high", "evidence": ["下单页 order placed→request complete = 1.30/1.30/1.29/1.39/1.35/1.38 s（01:52:20–01:59:13 六次采样），期间前端只做 1 次 ListRecommendations + 渲染", "同期 checkout RPC 本身仅 0.16–1.02 s，说明这 1.3 s 不在 checkoutservice", "product 页的 ad 调用总在请求末尾（adservice 收到后 1 ms 前端即完成），ad 到达时刻在请求开始后 1.2–1.4 s；rec 之前的 GetProduct+currencies+cart+Convert 与 POST /cart（1 个 RPC，172–287 ms）同量级", "frontend 45 s 窗口被限流周期 81/409=20%，即前端最多只能贡献约 20% 墙上时间（1.3 s 段里 ≤260 ms），其余约 1.0 s 只能是在等 rec 响应", "recommendationservice CPU 5m/200m、限流 0–1%、restartCount 0，说明不是自身 CPU 饥饿", "不调 rec 的接口：GET / 217–508 ms、POST /cart 172–287 ms、setCurrency handler 0 ms；调 rec 的接口：product 1260–1765 ms、cart 1241–2420 ms、下单 1461–2399 ms"], "explains": "product 页 ~1.5 s 中约 1.1 s（≈73%）；cart 页约 1.1 s（≈65%）；下单页约 1.3–1.4 s（≈60–70%）。告警的 p90 1699 ms / 下单中位 1692 ms 基本由它决定。", "alternatives": [{"mechanism": "network", "why_not_ruled_out": "rec 只调 productcatalogservice，而 productcatalog 对前端是毫秒级、0% 限流；但若 rec 自己到 productcatalog 的 gRPC 连接在按 ~1 s 退避重连（reconnect backoff），现象与“rec 内部等待”完全一样，没有 rec→productcatalog 的单次调用耗时数据可区分", "would_separate": "rec 侧记录每次 ListProducts 的耗时，或 productcatalog 侧按客户端区分的每请求延迟/连接建立次数，或 rec Pod 的 TCP 重传/连接churn 计数（对比 frontend Pod）"}]}, {"object": "boutique/deployment/frontend (pod frontend-579f55984f-qsq5m, rev 22, 01:50:26)", "role": "secondary", "mechanism": "cpu", "cause": "滚动更新把 CPU limit 200m→25m、request 100m→25m。25m = 每个 100 ms 周期只有 2.5 ms 配额，前端进程每次 CPU 突发都撞周期边界，实测 13m/25m、被限流周期 20%（81/409，45 s 窗口；启动以来 20%），给每个响应加约 200–300 ms 固定底座。", "confidence": "high", "evidence": ["rev 21 模板 limits.cpu=200m / requests.cpu=100m；rev 22（01:50:26）为 25m / 25m", "boutique_pod_metrics：frontend 13 m / 25 m，被限流周期 81/409（20% 窗口、20% 启动以来）", "POST /setCurrency handler 内 took_ms=0，但 loadgenerator 客户端观测中位 220 ms → 延迟发生在 handler 之前（进程调度）", "POST /cart 只有 1 个下游调用（cart.AddItem）却需 172–287 ms；GET / 12 个下游调用 217–508 ms，约为基线 10 倍以上"], "explains": "全接口约 200–300 ms 底座：占 GET / 的 60–70%、product 页的约 17%；它把「正常时没有请求超过 180 ms」里的 setCurrency/POST /cart/首页全部推过 180 ms 门槛。不解释 product/cart/下单页剩下的约 1.0 s。", "alternatives": []}, {"object": "boutique/deployment/cartservice (pod cartservice-7b9984dc9b-dmr28, rev 28, 01:50:47)", "role": "secondary", "mechanism": "config", "cause": "单副本滚动更新（同时新增 log-shipper sidecar）使 Pod IP 变化，01:51:07–01:51:30 约 20 s 内前端无法与 cartservice 建立连接（dial ClusterIP 10.96.137.209:7070 i/o timeout），期间所有取购物车的页面直接 500。", "confidence": "high", "evidence": ["10–12 个 500 全部是 could not retrieve cart: dial tcp 10.96.137.209:7070: i/o timeout（10.96.137.209 = cartservice ClusterIP）", "这些错误在 01:51:27–01:51:30 集中返回，对应请求 took_ms = 13750/15015/15391/15477/16782/16833/18147/18152/19205/19892/20019", "事件：cartservice 新 Pod 容器 01:50:48 Started，旧 Pod 01:51:09 Killing（单副本，先建后删）；01:51:30 之后 cart 调用恢复，cartservice 日志持续输出 GetCartAsync/AddItemAsync", "Pod 级 25–35% 限流出现在新增的 20m log-shipper sidecar 上（其 batch flushed 耗时 823–1191 ms），server 容器 limit 300m 与 rev 27 相同且无自身限流迹象"], "explains": "全部 500（10–12 个）和 13.7–20.0 s 的极慢请求（告警 p99 19205 ms、max 20020 ms）100%，约占整体请求的 3–5%；这是已结束的瞬时事件，不贡献当前持续的秒级变慢。", "alternatives": []}], "not_causes": [{"object": "boutique/deployment/productcatalogservice (productcatalogservice-7457c7c77f-7p7jp)", "why": "CPU 6m/200m、限流 0%（启动以来 0%）、无错误日志；前端首页直接调用它的 ListProducts 仍只要 217–508 ms，说明它对前端是毫秒级。rec 变慢不是它整体变慢导致（若它整体慢，首页会一起慢）。"}, {"object": "boutique/deployment/currencyservice (currencyservice-6df4cccbb9-t77x9)", "why": "日志中 Getting supported currencies…→conversion request successful 间隔仅 2 ms，200m limit 下限流 0–1%，CPU 7m；转换调用数量正常。"}, {"object": "boutique/deployment/shippingservice (shippingservice-78969f44cf-96gnq)", "why": "GetQuote received→completed 间隔 40 µs，限流 0%。"}, {"object": "boutique/deployment/paymentservice (paymentservice-78f6cfdf7f-lhnz7)", "why": "Charge invoked 与 Transaction processed 同一毫秒，限流 0%。"}, {"object": "boutique/deployment/emailservice (emailservice-558899d44c-gn4zx)", "why": "checkout 日志 payment→order confirmation email sent 仅 3 ms 间隔，限流 0–2%。"}, {"object": "boutique/deployment/adservice (adservice-6bfc5fc46c-prk7c)", "why": "收到 ad 请求后 1 ms 内前端请求即完成，CPU 4m/300m、限流 0–3%，不是 product 页的瓶颈。"}, {"object": "boutique/deployment/redis-cart (redis-cart-788fbddc7-glm42)", "why": "CPU 2m/125m、限流 0%，BGSAVE 成功（10 keys, 1021 bytes），日志无慢查询/错误。"}, {"object": "boutique/deployment/checkoutservice CPU 下调 (200m→120m, rev 28)", "why": "实测 CPU 1–2m/120m，被限流周期 0%（45 s 窗口）/1%（启动以来），没有配额不足的迹象；它的 RPC 延迟波动与配额无关（0–1% 限流）。"}, {"object": "cartservice 的 log-shipper sidecar 本身（20m/64Mi，读 Secret ops-jobs）", "why": "独立 cgroup，最多 20m CPU；它只读取/上报日志（batch flushed 823–1191 ms 是它自己被 20m 卡住），不占用 cartservice server 的 300m 配额，cartservice 的 GetCart/AddItem 持续正常返回；它只是触发这次滚动更新的配置改动，影响以部署空窗形式出现（已单列为一次因）。"}, {"object": "promo-feed-sync / catalog-crawler / uptime-checker（loadgenerator 镜像作业 Pod）", "why": "promo-feed-sync 虽被限流 89–91%，但 limit 只有 20m 且收发 0/0 包、CPU 1–2m；catalog-crawler/uptime-checker CPU ~0m、网络 0–0.6 包/s，均为空闲，且未出现在任何请求路径上。"}, {"object": "boutique 全部 Pod 的资源/重启类异常", "why": "restartCount 全为 0，无 OOMKilled、无 CrashLoopBackOff/ImagePullBackOff/Pending，内存用量 (7–86 Mi) 远低于上限；checkoutservice 与 recommendationservice 各有一次启动期 readiness 探针 1 s 超时，之后持续 Ready，属启动阶段，不影响稳态。"}], "unexplained": ["checkoutservice 自身 PlaceOrder 内部耗时在 0.15–1.08 s 之间大幅波动（01:52:18–01:54:22 十次下单：426/425/435/385/153/870/941/215/537/1083 ms，均含 cart.GetCart+GetProduct×N+Convert×N，到 shipping.GetQuote 为止）；这些下游在其它调用方视角都是毫秒级，现有权限下无法逐调用定位。", "recommendationservice 处理一次 ListRecommendations 约 1.0–1.4 s 时究竟在等什么（是进程内等待，还是它到 productcatalogservice 的 gRPC 连接按约 1 s 退避重连）——看不到 rec 侧对其下游调用的逐次耗时。", "告警聚合口径与实测的差异：告警称 165 s 内 300 个请求中位 362 ms，而 01:51:40–01:53:20 的抽样里约 60% 请求是 1.26–1.77 s 的产品页，按此构成中位应接近 1.5 s；两者统计样本构成不同，无法用现有数据对齐。"]}
```

补充一句方向性提示（不需要我执行）：把 frontend 的 CPU limit 恢复到 200m，并查清 recommendationservice 那次 01:50:38 重建后 ListRecommendations 为何要 ~1 s（重点看它到 productcatalogservice:3550 的连接是否在反复重连）；cartservice 单副本滚动造成的 20 s 空窗需靠多副本或 maxUnavailable=0 消除。
