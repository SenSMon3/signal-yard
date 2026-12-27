# 网关让等 8 秒，下一张工单怎么办？

[English](gateway.md) · [回放工单队列](https://sensmon3.github.io/signal-yard/shift/?lang=zh) · [任务如何重新入队](defer.zh-CN.md)

在仓库根目录用 Python 3.11 或更高版本运行。[这组演练](../signal_yard/drill.py)
会临时建一个 SQLite 库，在本机开 HTTP 服务。服务按脚本回复，时钟直接跳过等待，
不用装模型，也不用密钥。

```sh
python -m signal_yard drill --lang zh --budget 12 --after 8
python -m signal_yard drill --lang zh --budget 8 --json
python -m signal_yard drill --lang zh --event cancel --json
python -m signal_yard drill --lang zh --event late --json
python -m signal_yard drill --lang zh --status 503 --event repeat --budget 20 --json
python -m signal_yard drill --lang zh --status 401 --json
```

第一条命令里，A17 遇到 **429**。程序记下最早能重试的时间，把位置让给 B04。
第 1 秒，B04 已经拿到答复。第 8 秒，新的 worker 接手 A17，收到 **200**。
文件还剩 6 小时就会删除，所以分享链接也只能再用 6 小时。

| 改一个条件 | A17 收到的状态码 | 为什么停下 |
| --- | --- | --- |
| 总共只给 8 秒 | 429 | 等完刚好到截止时间，不能再发。 |
| 等待时取消 | 429 | 撤销工单时，排好的重试也一起撤销。 |
| 接手时已经晚了 | 429 | 再来领任务时已经到期。 |
| 给 20 秒，连续收到 503 | 503、503 | 演练只允许重试一次。 |
| 401 也带了等待时间 | 401 | 身份验证失败，先查凭据。 |

## 看清每一次调用

```sh
python -m signal_yard drill --trace-json shift.json
python -m pip install ".[trace]"
python -m signal_yard drill --otlp shift.pb
```

每次换个新文件名，已有文件不会被覆盖。第一条命令只要有 Python 就能用。
最后一条会写出 OTLP 二进制 `ExportTraceServiceRequest`，不会把数据发往采集器。

从 `harness.drill` 往下看，两个 `agent.decide` 下面各有一次 `gateway.attempt`。
第一次记下 429 和建议等待的 8 秒，第二次是 200。加上 `--event cancel` 就只剩第一次。

每段链路的耗时取自真实机器。那 8 秒走的是事件日志里的测试时钟。
链路属性里只留数值和标志位，想看答复和代码依据可以同时加上 `--json`。
[这个测试](../tests/test_drill_trace.py)会把二进制文件读回来，逐个核对响应码。

## 接自己的模型服务

默认不开重试。只给能安全重发的请求打开它。扣款、打印即使超时，也可能已经执行了。

先运行 `python -m signal_yard skills link-expiry` 阅读指令。在 Bash 里把审核过的
`revision` 赋给 `REV`，把新私有 SQLite 库的路径赋给 `DB`。`MODEL` 填模型名，
`URL` 填含 `/v1/chat/completions` 的完整地址，支持 HTTPS 或本机回环 HTTP。
请核对服务地址，选中的技能正文、对话和工具结果都会发过去。

```sh
python -m signal_yard --db "$DB" open link-a "文件还剩 6 小时，分享链接能用多久？"
python -m signal_yard --db "$DB" work --root signal_yard/fixture --jobs 1 \
  --endpoint "$URL" --model "$MODEL" --skill link-expiry --skill-revision "$REV" \
  --retry-window 30 --max-retries 1 --ttl 15 --timeout 3 --response-budget 6
python -m signal_yard --db "$DB" show link-a
```

如果 `work` 返回 `deferred`，在 `show` 的结果里找 `retry.retry_at`。
到点只重跑 `work`，或加 `--watch` 持续轮询。接手时会拿到新的租约编号。
[技能](skills.zh-CN.md)给模型提供指引。[让模型选技能](skill-eval.zh-CN.md)不会开启重试。

## 这几个秒数分别管什么？

- `--retry-window 30` 开启重试。从首次领取到写入答复，一共 30 秒。
  开启后才能设置 `--max-retries`，默认两次，例子中只给一次。重启不重置这两项。
- `--timeout 3` 限制单次套接字操作。`--response-budget 6` 限制连上以后的整次收发，
  即使对方不断零星发回数据也有效。它不包含域名解析和建连时间。
  已经发出的请求可能晚到，超过工单期限就不能用这份答复。
- `--ttl 15` 表示每次租期最多 15 秒，不能越过工单期限。两个网络超时值都要小于租期。

必须是 429 或 503，并且只有**一个**有效的 `Retry-After` 响应头，才会安排重试。
[解析器](../signal_yard/backpressure.py)接受 1 到 10 位半角数字表示的秒数，
或 GMT 格式的 HTTP 日期。等待时间向上取整，至少 1 秒。
响应头重复、只在正文里说要等多久、连接超时，都不会触发重试。

## 谁能接手？

[ChatPolicy](../signal_yard/model.py) 指定了技能或开启了重试后，
SQLite 会为这版工单保存 `binding_id`。换模型、换接口、开关重试、
改技能名或技能版本，都会在接手时被拒绝，新请求发不出去。
校验只区分有没有配置密钥，不包含密钥值。工作目录另行核对。

同一租户请在同一台可信主机上用相同的 `--root` 处理同一队列。
不同租户分库存放。想看进程真的中断后怎么恢复，可以跑[三进程接管实验](contenders.zh-CN.md)。
