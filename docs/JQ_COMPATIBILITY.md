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

在 Linux AMD64 环境使用 Python 3.11 或以上。分别准备来自上游发行页的 [1.6 jq-linux64](https://github.com/jqlang/jq/releases/tag/jq-1.6)、[1.7.1 jq-linux-amd64](https://github.com/jqlang/jq/releases/tag/jq-1.7.1) 和 [1.8.1 jq-linux-amd64](https://github.com/jqlang/jq/releases/tag/jq-1.8.1)。命令不联网。程序逐个核对大小、SHA-256、版本，仅在临时目录使用核对过的副本执行内置合成样例。程序不接受外部查询，输出文件需要使用新路径。其他 jq 对照继续固定使用 1.8.1。

~~~sh
python3 -I -S -B scripts/jq_compat_controls.py \
  --jq16 ./1.6/jq-linux64 --jq171 ./1.7.1/jq-linux-amd64 \
  --jq181 ./1.8.1/jq-linux-amd64 --out ./jq-compat.json
python3 -B -m pytest -q tests/test_jq_compat_controls.py
~~~

校验值来自[1.6 校验清单](https://raw.githubusercontent.com/jqlang/jq/master/sig/v1.6/sha256sum.txt)、[1.7.1 校验清单](https://github.com/jqlang/jq/releases/download/jq-1.7.1/sha256sum.txt)及[1.8.1 校验清单](https://github.com/jqlang/jq/releases/download/jq-1.8.1/sha256sum.txt)。单测可在没有 jq 的环境运行，实际版本对照须另跑第一条命令。
