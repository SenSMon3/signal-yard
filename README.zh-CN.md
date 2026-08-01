# Signal Yard

[English](README.md) · [看回放](https://sensmon3.github.io/signal-yard/?lang=zh) · [演示合集](https://sensmon3.github.io/demos/?lang=zh)

一个用 Python 写的 Agent 调度器。几个 worker 可以同时查同一份代码，每个讨论串的消息和查找进度都存在 SQLite 里。

比如有人问「导出的文件多久过期？」查到一半，对方补了一句「我问的是分享链接」。文件能存 30 天，链接只有 24 小时有效。要是第一条回答来得更晚，用户会收到哪条？

[![两条轨道同时运行，追问到来后，旧回答在进入收件箱前被拦下。](docs/yard.svg)](https://sensmon3.github.io/signal-yard/?lang=zh&run=redirect&step=15)

[拦下迟到的回答](https://sensmon3.github.io/signal-yard/?lang=zh&run=redirect&step=15) · [中断后接着查](https://sensmon3.github.io/signal-yard/?lang=zh&run=recovery&step=10) · [等用户补充信息](https://sensmon3.github.io/signal-yard/?lang=zh&run=clarify&step=3)

## 跑一次

先试试 `python -m lab.crossing`。文件能存 30 天，分享链接只有 24 小时有效。第一轮问到一半换了问题，后两轮问题没变。

```text
follow-up  A=stale   B=done  outbox=1  Share links expire after 24 hours.
crash      A=killed  B=done  outbox=1  Exports expire after 30 days.
drip       A=stale   B=done  outbox=1  Exports expire after 30 days.
```

[实验脚本](lab/crossing.py)会启动子进程，通过本机 HTTP 服务按脚本返回模型响应。加上 `--json` 能看到两个候选答案、SQLite 事件和最终进入发件箱的内容。[测试](tests/test_adversarial_concurrency.py)还会在等待响应时终止子进程，或让服务端慢慢返回数据，直到租约过期。

用 Python 3.11 或更新版本，在仓库根目录执行。默认只用标准库，不用配密钥。

```sh
python -m signal_yard demo --scenario redirect
python -m signal_yard ask --root signal_yard/fixture "How many attempts do webhooks get?"
```

第一条命令的最后一行事件是 `stale`。在 #42 的发件箱里，只能看到链接 24 小时过期的回答。第二条命令会返回 [webhooks.py 第 3 行](signal_yard/fixture/webhooks.py#L3)，把首次投递算在内，一共尝试三次。

## 试试追问

下面把两条[示例评论](examples/)导入一个新库，再启动两个 worker 处理队列。

```sh
python -m signal_yard --db demo.sqlite ingest examples/comment.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite ingest examples/follow-up.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite work --root signal_yard/fixture --jobs 2
python -m signal_yard --db demo.sqlite outbox
```

同一条评论重复导入，队列里也只有一份。`ingest` 读取可信的 GitHub `issue_comment` 文件，认 `/yard ask`、`/yard reply` 和 `/yard cancel` 三个命令。它不会启动 webhook 服务，也不会向 GitHub 发评论。

想边跑边问，可以在一个终端开着 `work --watch`，另一个终端用 `open`、`reply` 和 `cancel` 操作同一个库。[运行说明](OPERATIONS.md)里有完整命令和状态表。

## 接模型

默认按关键词查找，直接把匹配的代码行返回来。要让模型自己选工具，可以接支持 JSON 对象输出的 Chat Completions 服务。把 `local-model` 换成你服务里的模型名。

```sh
python -m signal_yard ask --root signal_yard/fixture --model local-model --endpoint http://127.0.0.1:8000/v1/chat/completions "When do share links expire?"
```

服务需要认证时，先设置环境变量 `YARD_API_KEY`，再加 `--api-key-env YARD_API_KEY`。模型会收到对话和工具查到的源码片段。建议单独准备一小份去掉敏感信息的代码，把数据库放在目录外。远程服务需要 HTTPS。

命令行接模型时，默认单次读写最多等 25 秒，连接建立后整次 HTTP 请求和响应最多等 45 秒。加 `--response-budget 35 --ttl 60` 可以给建连和写库多留些时间。域名解析、建连和 TLS 握手另算。

## 引文对了，答案就对吗

原文写 24 小时，模型可以一字不差地引用它，转头却回答 999 小时。[这个反例](tests/test_evidence.py)一直保留在测试里。只引一个字母或一个句号会被退回，核对原文也无法判断模型有没有读懂它。

只想看原文，给 `ask` 或每个 `work` 进程加 `--quotes-only`。发件箱里的最终答案只保留核对过的引文。模型仍可能选错段落。

## 中途出问题会怎样

- 收到追问后，讨论串的版本号加一。旧 worker 再回来，只能记下一条 `stale` 事件。
- worker 中途退出，已经完成的查找会保留。租约过期后，另一个 worker 可以接着上次的进度往下查。
- 回答里引用的代码要在本轮查到过。写入发件箱前还会再读一次原文件，核对行号和原文。引文对得上，模型也有可能理解错。

把路由和执行分开的做法参考了 [DeepSeek 公开的 Superagent 原型](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md)。调度、存储和只读工具在本仓库独立实现，运行时不需要 DSH。

## 测试和回放

```sh
python -m unittest discover -s tests
python -m lab.render
```

测试用临时目录和本机模拟服务。HTTPS 测试用 `openssl` 生成一次性证书，没装这个命令会跳过该项。网页播放的是 Python 调度器在可控时钟下跑出的[事件记录](docs/runs.js)，浏览器里不用填密钥。恢复场景在两个步骤之间断开 worker。另有一个[进程中断测试](tests/test_store_crash.py)会在事务尚未提交时直接退出子进程。
