# 签收第 14 天，还能退吗？

[English](runner.md) · [退货条款](../examples/returns.md) · [测试](../tests/test_runner.py)

客服可以查条款、核对日期。打印面单要另行审批。在仓库根目录用 Python 3.11 或更新版本运行这段代码。

```python
from signal_yard.runner import Runner, RunnerError
from signal_yard.workspace import Workspace

desk = Runner(allowed={"lookup", "eligibility"}, timeout=3)
policy = {"returns.md": Workspace("examples").document("returns.md")}
decision = desk.run("eligibility", {"age_days": 14}, documents=policy)
print(decision["eligible"], decision["citations"][0]["line"])  # True 3
try:
    desk.run("print", {}, documents={})
except RunnerError as exc:
    print(exc.code)  # denied
```

第 14 天还在期限内，依据是手册第 3 行。把 14 改成 15，结果就变成 `False`。接入工单时，由宿主程序选定条款，从订单里读取签收天数。模型只能提议做哪项检查。

## 可以查什么

- `lookup` 按原文查找，忽略大小写，按文件名和行号排序。`query` 限单行，最多 200 个字符。`limit` 可以填 1 到 10，默认返回前 5 条。还有结果时，`truncated` 为真。
- `eligibility` 的 `age_days` 是 0 到 100,000 之间的整数。单独准备一份政策文件，只写一条规定，格式为 `Returns accepted within 14 days of delivery.`，数字可换成 1 到 9999。可以加空行和标题 `# Returns`。如果有第二句，即使只是重复原文，也要先请人核对。

两项检查都通过 `citations` 给出文件名、从 1 开始的行号和原文。查政策请传完整文件，搜索片段可能漏掉例外条款。如果手册随时会改，交给客服前应再次核实。

## 子进程会收到什么

`snapshot(documents)` 校验名称和文本，复制字典并统一换行符。它会先计算 JSON 转义后的大小，为查询参数留足空间。`Runner.run` 发送前还会检查整条消息的大小。文件名只是随正文传入的相对名称，子进程不会用它打开文件。直接传入文本的调用方要先去掉机密内容。

| 每次调用 | 上限 |
| --- | --- |
| Markdown 或纯文本文件 | 16 份，UTF-8 正文合计 128 KiB |
| 行数和行长 | 合计 4,096 行，含末尾空行，每行 500 个字符 |
| 管道两端的 JSON | 请求 256 KiB，回复 32 KiB |
| 超时 | 默认 3 秒，大于 0 且最多 60 秒 |

请求未授权的操作时，连子进程都不会启动。通过检查后，宿主用 `-I -S -B` 启动独立的 Python 解释器。环境变量只在 Windows 上保留 `SystemRoot`。超时预算覆盖管道读写和子进程运行，系统创建进程与清理资源可能额外耗时。子进程卡住时，宿主会终止并回收它。Linux 上另设 192 MiB 的虚拟地址空间上限，原有限制更低时沿用原值。

[内置程序](../signal_yard/_worker.py)仍拥有当前系统账号的权限，只运行这两项经过审核的操作。请勿在这里加载第三方 Python 代码。商家要自定义天数判断，可看[可选的 WebAssembly 规则](wasm.zh-CN.md)。

退货超期会得到 `eligible=False`。检查本身失败会抛出 `RunnerError`。记日志时只取 `exc.code`。`missing_rule` 和 `ambiguous_rule` 表示条款需要复核。`denied`、`invalid` 和 `limit` 表示权限、参数或容量有问题。`timeout` 和 `worker` 表示本次没有可用结论。
