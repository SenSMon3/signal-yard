# 从改口到丢回执

[项目首页](../README.zh-CN.md) · [English](walkthrough.md) · [网关重试](gateway.zh-CN.md)

## 刚才那张面单打出来了吗？

打印机收到了任务，回执却丢了。先[用原单号再发一次](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&step=lost&printer=retry)，再换一台[记不住单号的打印机](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&step=lost&printer=manual)试试。

[![签收第 12 天，已发出一次打印请求，还没拿到回执](dispatch/desk.zh-CN.png)](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&step=lost)

[另一单 R-205](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&age=21&policy=during&step=check) 连打印这一步都走不到。买家签收了 21 天。程序刚查完手册，退货期限就从 30 天改成了 14 天。

这 [18 条路径](dispatch.zh-CN.md)用六个项目在本机跑过。模型按脚本回复，打印机用 SQLite 模拟。可以跟着两笔订单看 [Redis 队列、网关和组批](dispatch-infra.zh-CN.md)，也可以直接看[记忆检索](memory.zh-CN.md)、[工具子进程](runner.zh-CN.md)和 [Wasmtime 规则](wasm.zh-CN.md)。要从别的客户端查退货条款，可以用 [MCP 服务](mcp.zh-CN.md)。

### 买家最后说算了

Qwen2.5 0.5B 还想接着查退货资格。我在本机另测了 [16 条中英文消息](intent-eval.zh-CN.md)，它猜对了 8 条的意图。[试试先发一条新消息，再点上一次的确认](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&trial=late)。

在仓库根目录用 Python 3.11 或更新版本跑下面三条命令，依次检查面单记录、给保存的模型回答打分、[重跑买家确认流程](confirmation.zh-CN.md)。不用配密钥。

```sh
python -m lab.dispatch
python -m lab.intent_eval
python -m lab.confirmation
```

## 文件再过 6 小时就删了，分享链接还能用满 24 小时吗？

之前程序只搜到 `LINK_TTL` 这一行，答了 24 小时。现在可以[拖动滑块试一试](https://sensmon3.github.io/signal-yard/?lang=zh&run=deadline&hours=6)，也可以在仓库根目录用 Python 3.11 或更新版本直接问。

```sh
python -m signal_yard ask --root signal_yard/fixture "文件还剩 6 小时，分享链接能用多久？"
```

> 链接还能用 6 小时。文件先过期。

程序会读[两个常量和取较早时间的那行代码](../signal_yard/fixture/exports.py#L5-L10)。回复里附上这三行，计算用到的数值放在 `details.deadline`。保存前还会重新查一遍。哪怕原来的三行一字没动，新加的文件里也可能有另一套规则。

[试着加一份冲突的规则](https://sensmon3.github.io/signal-yard/?lang=zh&run=deadline&hours=6&policy=conflict)，程序会先问你以哪个文件为准。选 `legacy.py`，链接就只能用 4 小时。[本地实验](../lab/deadline.py)会在临时目录里建好这两个文件。

```sh
python -m lab.deadline --hours 6 --scope legacy --lang zh
```

这项检查只认[几种明确的 Python 写法](../OPERATIONS.md#expiry-rules)，不会执行查到的代码。要核对别的规则，也可以[自己注册只读工具](../OPERATIONS.md#add-a-read-only-check)。

## 从示例代码里找答案

下面两条命令只用标准库，不用配模型和密钥。

```sh
python -m signal_yard demo --scenario redirect
python -m signal_yard ask --root signal_yard/fixture "How many attempts do webhooks get?"
```

第一条命令回放 #42 里的追问，最后一条事件是 `stale`。第二条查 webhook 最多投递几次，返回 [webhooks.py 第 3 行](../signal_yard/fixture/webhooks.py#L3)的原文。算上第一次，一共三次。

## 处理追问和中断

[![收到追问后，两个进程各自查找，只有新问题的答案进入发件箱。](yard.svg)](https://sensmon3.github.io/signal-yard/?lang=zh&run=redirect&step=15)

[回放第 15 步](https://sensmon3.github.io/signal-yard/?lang=zh&run=redirect&step=15)里，A 查到导出文件能保留 30 天。用户已经补充说，想问的是分享链接多久过期。B 先查到答案，链接最长有效期是 24 小时。

```sh
python -m lab.crossing follow-up
```

```text
follow-up  A=stale   B=done  outbox=1  Share links expire after 24 hours.
```

两个进程都查完了，发件箱里只有 B 的回复。加 `--json` 可以看到两份候选答案。[实验脚本](../lab/crossing.py)在本机用 HTTP 服务模拟模型。运行 `python -m lab.crossing` 还能复现进程退出和响应拖到租约过期两种情况。

| 发生的事 | 处理方式 |
| --- | --- |
| 用户追问 | 问题的版本号加一，重新查找。旧任务即使完成了，也只能记一条 `stale` 事件。 |
| [进程中途退出](https://sensmon3.github.io/signal-yard/?lang=zh&run=recovery&step=10) | 租约过期后，接手的进程可以复用同一版本里已经完成的工具调用。 |
| 等 SQLite 写锁时租约过期 | 拿到锁后再查一次租约，放弃写入过期的回复。 |

[等用户补充信息](https://sensmon3.github.io/signal-yard/?lang=zh&run=clarify&step=3)时，对话会保留。追问到达之前已经写进发件箱的回复也会保留。

## 导入评论

用一个新数据库导入两条[示例评论](../examples/)，启动两个 worker，然后读本地发件箱。

```sh
python -m signal_yard --db demo.sqlite ingest examples/comment.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite ingest examples/follow-up.json --repo paperkite/app --allow ada
python -m signal_yard --db demo.sqlite work --root signal_yard/fixture --jobs 2
python -m signal_yard --db demo.sqlite outbox
```

`ingest` 只应导入你信任的 GitHub `issue_comment` 文件，支持 `/yard ask`、`/yard reply` 和 `/yard cancel`。ID 和内容相同的评论只处理一次。程序不监听 webhook，也不会往 GitHub 发评论。

想边查边问，在一个终端运行 `work --watch`，另开终端用 `open`、`reply` 和 `cancel` 操作同一个数据库。[运行手册](../OPERATIONS.md)里有完整命令。

## 让模型选择工具

模型可以选搜索、读文件，也可以调用 `deadline`。只有选了这个工具才会核对两个期限。模型如果只用搜索，仍有可能单独引用“24 小时”那一行。要接入模型，选一个支持 JSON 对象输出的 Chat Completions 服务，把 `local-model` 换成服务端提供的模型名。

```sh
python -m signal_yard ask --root signal_yard/fixture --model local-model --endpoint http://127.0.0.1:8000/v1/chat/completions "When do share links expire?"
```

服务需要认证时，先设置 `YARD_API_KEY`，再传入 `--api-key-env YARD_API_KEY`。模型会收到对话和工具查到的代码。建议选一小份不含密钥的代码，把数据库放在目录外。连接远程服务请用 HTTPS。

单次读写默认最多等 25 秒。连接建立后，整次 HTTP 请求和响应共用 45 秒。域名解析、建连和 TLS 握手另算。可以用 `--response-budget 35 --ttl 60` 给建连和写库多留些时间。详见[超时设置](../OPERATIONS.md#limits-worth-knowing)。

### 引用检查

程序会确认这轮查找确实读到过引文，写入回复前再从原文件核对位置和内容。只引一个字母或一个标点会被拒绝。[有个测试](../tests/test_evidence.py)里，模型准确引用了“24 小时”，却回答“999 小时”。这段引文本身能通过检查。

只想看原文，给 `ask` 或每个 `work` 进程加 `--quotes-only`。这样回复里只有核对过的片段，模型仍然可能选错段落。
