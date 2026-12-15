# HolmesGPT 亚秒日志窗口复现

**仓库锁定的版本会丢掉请求起止时间的小数秒。** 用原版过滤函数查询同一秒内的 500 至 830 毫秒，3 行合成日志全部通过文本筛选，最终显示 0 行。只把窗口扩大到整个 1 秒，3 行全部显示。给时间参数加上等价的 UTC+08 偏移量后，仍能复现。

这为[学习轨迹中的空窗现象](LOG_WINDOW.md)提供了一个可复现的机制。单条轨迹缺少容器原始时间戳时，无法证明某个历史空页一定由该机制导致。本实验只用合成输入，没有读取历史记录或修改任何线上行为。

## 原因

[运行镜像配置](../docker/runner.Dockerfile) 的 `27c623e` 对应 [HolmesGPT 完整提交](https://github.com/HolmesGPT/holmesgpt/commit/27c623ee3ab074734cf0d72964bafd11245b5f80)。该提交中有三处关键行为。

1. [请求时间转换](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/utils.py#L32-L43) 将绝对时间转成整数秒。[起止参数处理](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/utils.py#L90-L136) 对两个端点都执行这一步。
2. [容器日志解析](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes_logs.py#L298-L375) 从每行前缀取得容器时间，按整数毫秒保存。正文里的应用时间即使有纳秒精度，也不会用作这个过滤器的时钟。
3. [日志过滤](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes_logs.py#L677-L785) 将端点乘 1,000，先匹配文本，再按包含两端的区间筛选容器时间，最后取显示上限。这样同秒查询只能留下恰好落在该整秒第 0 毫秒的记录。没有可用容器时间的行会绕过该检查。页脚显示文本已匹配的行数，查询仍可能因时间过滤得到空页。

## 合成对照

表中全部数字均为相对某个合成整秒的毫秒偏移。实际区间中的两个端点都包含。每组都使用同一个匹配文本与 20 行上限，未触发截断。

| 场景 | 请求范围 | 实际区间 | 容器时间 | 最终显示的容器时间 |
| --- | --- | --- | --- | --- |
| 同一秒，UTC | 500 至 830 | [0, 0] | 581、612、799 | 空 |
| 相同时间，UTC+08 | 500 至 830 | [0, 0] | 581、612、799 | 空 |
| 整秒对照 | 0 至 1,000 | [0, 1,000] | 581、612、799 | 全部 |
| 早于起点 | 500 至 830 | [0, 0] | 0、581 | 0 |
| 跨秒 | 800 至 1,600 | [0, 1,000] | 400、910、1,000、1,400 | 400、910、1,000 |
| 右端点 | 0 至 1,000 | [0, 1,000] | 1,000、1,001 | 1,000 |
| 两个时钟相反 | 0 至 1,000 | [0, 1,000] | 500、1,700，应用时间分别为 1,700、500 | 500 |
| 无前缀时间 | 500 至 830 | [0, 0] | 缺失，正文应用时间 590 | 该行保留 |

一个实用的复查办法是保留 Pod、过滤器和条数上限，把起点向下、终点向上扩到整秒。如果结果仍受行数上限影响，应标记覆盖不完整。需要精确比较时应保留容器原始时间，逐行按目标区间复核。只拿到应用时间时，最多标记可能相关的活动。离线轨迹审计使用左闭右开的应用时间窗口，不能替代上游对容器时间的闭区间判断。

## 本机复跑

[复现脚本](../scripts/log_window_repro.py) 不下载代码，不调用 kubectl，不启动服务。使用本地已有的上述提交，或将以下三个上游原始文件保持原目录结构和字节不变地放入一个独立目录。脚本在执行任何上游定义前校验全部文件的 SHA-256，不接受换行被转换的副本或其他版本。

- [holmes/plugins/toolsets/utils.py](https://raw.githubusercontent.com/HolmesGPT/holmesgpt/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/utils.py)
- [holmes/plugins/toolsets/logging_utils/logging_api.py](https://raw.githubusercontent.com/HolmesGPT/holmesgpt/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/logging_utils/logging_api.py)
- [holmes/plugins/toolsets/kubernetes_logs.py](https://raw.githubusercontent.com/HolmesGPT/holmesgpt/27c623ee3ab074734cf0d72964bafd11245b5f80/holmes/plugins/toolsets/kubernetes_logs.py)

本次用 Python 3.12.10、Pydantic 2.13.4、python-dateutil 2.9.0.post0，依赖按[上游 poetry.lock](https://github.com/HolmesGPT/holmesgpt/blob/27c623ee3ab074734cf0d72964bafd11245b5f80/poetry.lock) 的版本和摘要核验，临时解压到仓库外。没有安装完整 HolmesGPT。以下命令在仓库根目录运行，第二行使用能导入上述依赖的 Python，并将路径替换为上游源码根目录。

```powershell
python -m pytest tests/test_log_window_repro.py -q
python scripts/log_window_repro.py --source C:\temp\holmes-source
```

第一行只测试本地脚本的输入、来源校验、配对数据和结果核验，不依赖外部源码。第二行执行上游的参数模型、容器行解析、两个来源合并、过滤、格式化和空页判断。脚本用合成文本替代获取当前容器日志的操作，前一容器返回空串，工具外层返回对象用轻量数据结构代替。没有验证实际容器日志采集、调用方截断或模型如何处理结果。

第二行通过后输出 8 组检查结果。每组核对实际端点、文本匹配数、展示条数、状态与逐行编号，任一不符即失败。`returned` 是相对该组合成输入、从 0 开始的行编号。未来升级 HolmesGPT 时应重新检查原代码和这些行为，避免直接沿用当前版本的结论。

## 可选的毫秒修正

普通运行维持上游实现。对同一批合成输入加一次 `--compare`，在同一个解释器内依次检查原实现与修正实现。

~~~powershell
python scripts/log_window_repro.py --source C:\temp\holmes-source --compare
~~~

已安装锁定包时，可用 `--installed` 替换 `--source` 和目录。每个条件都核对实际端点，包括原来就正确的整秒、右端点、应用与容器时钟相反、没有前缀时间的对照。以下为运行锁定函数后的结果。单位为毫秒，表格列出实际显示的容器时间。

| 查询区间 | 原实现 | fixed-ms-v1 |
| --- | --- | --- |
| 500 至 830，UTC 与 UTC+08 | 空 | 581、612、799 |
| 500 至 830，恰有整秒日志 | 0 | 581 |
| 800 至 1600 | 400、910、1000 | 910、1000、1400 |

**接入范围**　只有单跑 pilot 和批量 batch 支持 `--log-window-ms`。Windows 启动器对应 `-LogWindowMs`。默认关闭。为两组指定不同的新 tag 和相同的题、模型、技能、提示、步数与启动上限。选中实验时只用当前解释器中的标准 Holmes 包。启动前核对上游三个文件的摘要，拒绝自定义二进制和旧版 YAML 开关。子进程进入标准 CLI 前再次核对已加载模块，仅调整 Kubernetes 日志工具自己的时间转换入口。启动 CLI 前还在实际加载的过滤函数上检查 3 条合成输入，只能保留 581 毫秒的那一条。自检失败即退出。脚本不改 site-packages 和其它工具。移除参数恢复上游行为。出现 `log_window_mode=fixed-ms-v1` 表示调查启用了该实现，不能证明模型实际调用过相关查询。

**固定条件**　两个端点都为带时区的绝对时间、至少一个端点有小数秒，才按上游容器时间解析器的毫秒精度处理。使用同一闭区间规则，保持无前缀时间行的既有处理。相对秒数、缺省端点、没有时区的日期以及整秒查询沿用原路径。比毫秒更细的时间仍会丢失精度。不会改变日志留存、截断方式、匹配词或请求数量。

镜像 CI 在禁网容器中分别执行对照和带适配器的 CLI 帮助。这里的实测覆盖经过摘要核对的上游函数和本地进程替身，尚未验证完整镜像、真实集群采集和最终排障准确率。
