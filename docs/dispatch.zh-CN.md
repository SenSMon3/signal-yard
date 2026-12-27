# 打印机没回话，再发一次吗？

[试试退货工作台](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh) · [English](dispatch.md) · [18 条运行记录](dispatch/orders.json)

R-184 签收了 12 天，还能退。你点了批准，打印机已经出纸，工作台却没收到回执。

这时候再发一次，可能多打一张。得先看打印机认不认上次的任务编号。

| 情况 | 工作台怎么处理 | 打印请求 | 面单 |
| --- | --- | ---: | ---: |
| [丢了回执，打印机会去重](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&printer=retry&step=lost) | 用原编号再发一次，拿到原回执 | 2 | 1 |
| [丢了回执，打印机不去重](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&printer=manual&step=lost) | 暂停重试，查到原面单后补录回执 | 1 | 1 |
| 正常收到回执 | 下次直接读回执 | 1 | 1 |
| 人工拒绝 | 停在审批这一步 | 0 | 0 |

[实验代码](../lab/dispatch_receipt.py)用另一个 SQLite 库模拟打印机。请求和面单各记一张表。打印机写完面单，程序丢掉返回值，再重新打开两个库。任务租约是 100 毫秒，实验把回执库的时钟往前拨了 101 毫秒。

人工核对这一步也由脚本代做。它按订单找到唯一匹配的面单，才补录回执。实际操作中，查不到记录也可能是打印任务还没结束，不能据此认定没打过。

## 换一笔订单

[切到 R-205](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&age=21&policy=during)。买家签收了 21 天。手册原先写着 30 天内可以退，刚查完，第 3 行就改成了 14 天。

如果改得早，[记忆库](memory.zh-CN.md)会直接跳过旧笔记。要是写回复时才改，[Agent](../signal_yard/runtime.py) 会放弃刚才的结论，再查一遍。第 21 天已经超期，打印机会收到零次请求。

[只读工具](runner.zh-CN.md)拿到的是一份手册快照，没有打印权限。加上 `--wasm` 后，[商家的规则](wasm.zh-CN.md)会再算一次。两个判断不一致时，发件箱只记失败，不会留下“可以退货”的答复。

[Source Window](https://github.com/SenSMon3/source-window) 核对引用。符合条件的订单才交给 [Tool Receipts](https://github.com/SenSMon3/tool-receipts) 审批。订单、签收天数、手册版本都绑在这次审批上。这里用的是本地手册，远程条款更新和真实打印不在同一个事务里。

如果买家说不退了呢？[另一个实验](confirmation.zh-CN.md)拿本地模型答错的一条消息，分别试了旧按钮、取消和重复点击。

## 在本机跑一遍

进入 Signal Yard 源码目录，使用 Python 3.11 或更新版本。先用标准库核对网页里的记录。

```sh
python -m lab.dispatch
```

想重新跑一遍，把 Source Window、Tool Receipts 和 Signal Yard 放在同一个父目录下。新建并激活虚拟环境，确认 SQLite 支持 FTS5。

```sh
python -m pip install ".[wasm,trace]" ../source-window ../tool-receipts
python -m lab.dispatch --rebuild --wasm --otlp run.pb --write local.json
python -m lab.dispatch --check local.json
```

`--rebuild` 只复用两条已录好的工具建议。每条路径单独建临时目录。四种可以退货的情况各跑四条处理路径，另外两种已经超期，合计 18 条。

要把 Redis 队列、Model Ferry 和 Batch Lane 也跑起来，先按[联调说明](dispatch-infra.zh-CN.md)准备环境。Node 会执行队列目录下的代码，请使用可信的源码。五个仓库的版本见 [CI 配置](../.github/workflows/ci.yml)。

```sh
python -m lab.dispatch --live .. --wasm --otlp full.pb --write live.json
```

这次实测两笔订单各提交两次，队列留下两个任务，网关转发两次，Batch Lane 把两条输入合成一批。请求到达时间相隔较长时，可能分成两批。模型服务按固定样例返回建议。

## 看执行时间

网页下方展开“六个项目如何配合”，能看到选中分支的耗时。每条记录包含步骤名、父步骤下标和起止时间，单位是微秒，从这条分支开始算。耗时包括本机读写数据库和启动 Python 进程。动画放慢了，人工审批也由脚本代做。

[追踪模块](../signal_yard/tracing.py)只收集限定的步骤名、计数和状态，不记录提示词、文件内容和异常原文。`--otlp` 把 [OTLP](https://opentelemetry.io/docs/specs/otlp/) 二进制请求写到本地。用下面几行可以核对打印请求和最终出单数。

```python
from pathlib import Path
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

record = ExportTraceServiceRequest.FromString(Path("full.pb").read_bytes())
spans = record.resource_spans[0].scope_spans[0].spans
for span in spans:
    if span.name == "receipt.recover":
        print({a.key: a.value.int_value for a in span.attributes if a.value.HasField("int_value")})
```

[MCP 客户端示例](mcp.zh-CN.md)只开放查询和退货资格核对。打印仍由工作台处理。

## 测试演示页面

[浏览器测试](../tests/browser/dispatch.test.cjs)把 18 条路径用中英文各点一遍，核对请求数和面单数，还会打开旧的确认按钮切换语言，再试一份缺了分支的记录。测试直接读取本地文件，不访问线上演示。

需要 Node.js 24 和 Chrome。浏览器装在其他位置时，用 `CHROME_PATH` 指向可执行文件。

```sh
npm --prefix tests/browser ci --ignore-scripts
npm --prefix tests/browser test
```
