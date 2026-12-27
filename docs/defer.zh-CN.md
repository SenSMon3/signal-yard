# 网关说，八秒后再试

[English](defer.md) · [执行逻辑](../signal_yard/runtime.py) · [测试](../tests/test_defer.py) · [多进程抢单实验](contenders.zh-CN.md)

网关返回 `429 Retry-After: 8` 时，另一个买家还在排队。当前进程把下次能重试的时间写进 SQLite，交还租约，接着处理下一单。八秒后，换个进程也能接手。

## 跑一单退货

在仓库根目录用 Python 3.11 以上版本运行。第一个策略模拟限流，第二个策略用预先记录的工具选择。时间由示例推进，[退货条款](../examples/returns.md)会从磁盘实际读取。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from signal_yard.returns import CheckPolicy, ReturnCheck
from signal_yard.runner import Runner
from signal_yard.runtime import Harness, RetryLater
from signal_yard.store import Store


class Busy:
    def decide(self, messages, steps):
        raise RetryLater(8)


with TemporaryDirectory() as tmp:
    db = Path(tmp) / "inbox.sqlite"
    store = Store(db)
    store.submit("q1", "order-9", "kim", "Can I return it?", kind="open", now=100)
    first = Harness(store, "examples", clock=lambda: 100, policy=Busy(),
                    retry_window=30, max_retries=1, max_attempts=1)
    assert first.claim("one").run().state == "deferred"
    pending = store.retry_status("order-9")
    assert (pending["retry_at"], pending["deadline"]) == (108, 130)
    assert store.outbox() == []

    now = 107
    second = Harness(
        Store(db), "examples", clock=lambda: now, max_attempts=1,
        policy=CheckPolicy(9, {"name": "eligibility", "age_days": 9}),
        evidence_tools={"eligibility": ReturnCheck(9, Runner(allowed={"eligibility"}))},
    )
    assert second.claim("two") is None
    now = 108
    result = second.claim("two").run()
    assert (result.state, result.rev, result.token) == ("done", 1, 2)
    print(store.outbox()[0]["text"])
```

输出是 `Day 9 is within the 14-day return window.`，即签收第九天还在十四天退货期内。把第一个进程的 `retry_window` 改成 5，第一次调用就会返回 `failed`。再等八秒肯定超时，失败原因是 `deadline`。

## 接上 HTTP 网关

先确认同一请求可以安全重发。创建 [ChatPolicy](../signal_yard/model.py) 时传入 `honor_retry_after=True`，再给 Harness 设置 `retry_window`。用命令行时，加上 `--retry-window 30 --max-retries 1` 就能同时打开这两个选项。只有状态码为 429 或 503、且只收到一个[格式有效的 Retry-After 响应头](../signal_yard/backpressure.py)才会触发延时。响应头有歧义，或只在正文里写了等待时间，都不会重试。

## 哪个进程能接手

开启响应头重试或启用技能后，ChatPolicy 会提供一个配置指纹 `binding_id`。首次领取时，数据库把它记在这一版问题上。接手进程若换了网关地址、模型、重试开关或技能版本，还没拿到对话就会收到 `InputRejected`。直接调用 `Store.claim()` 同样会被拒绝。即使任务已过期，也要由配置匹配的进程记录失败。重启不会让任务多出几秒或几次重试机会。

重启时仍要配好客户端、凭据和工具。认证信息只记录是否提供了密钥，计算指纹时不会用到密钥内容，可以正常轮换。自定义策略可以通过同名属性提供稳定的 SHA-256 指纹，格式为 64 位小写十六进制字符串。

绑定只管这一版问题。它在等待时，本地进程照样能接另一单。等它排到就绪队列最前面，配置不匹配的进程会停在这里。买家追问后，可以为新问题另选策略，但新策略也会看到之前的对话，所以同一会话要交给有权读取全部历史的进程。指纹能防止进程接错单，无法限制有权直接读写数据库的人。

## 接手后从哪一步继续

由宿主代码抛出 `RetryLater(秒数)`，参数须为有限正数。聊天内容和模型输出里写了“等八秒”，不会触发调度。

| 事件中的 phase | 接手后做什么 |
| --- | --- |
| `decide` | 带上原对话和已保存的步骤，再问一次模型。事件中的工具名为 `model`。 |
| `inspect` | 直接重试上次选中的只读工具，仍要核对[买家的确认](confirmation.zh-CN.md)。 |
| `verify` | 保留第一次的证据。先根据旧证据整理答复，发出前再核对一遍。发现条款变了就重新取证。 |

一次成功的核对通常读两次条款，第一次取证，第二次查证据有没有变。网关请求数要在请求发出的位置单独统计，不能用读取次数或租约编号推算。`resolve` 只处理已保存的数据。扣款、打印等写操作需要另外做幂等控制。

## 时间、次数和失败原因

- `retry_window` 默认关闭。打开后从首次领取开始计时，**连同正常处理时间一起算**。绝对截止时间和 `max_retries`（默认 2）写入数据库，重启也不重算。各进程要使用同一时钟。正在执行的网络请求可能晚于截止时间返回，还要单独设置网络超时。
- 当前进程收到 `deferred`，队列里的状态仍是 `queued`。`drain()` 做完眼前能做的事就返回，到点后再调用一次，也可以用 `watch()` 轮询。接手时租约编号递增。主动交还租约不占崩溃重试次数，之前的崩溃也不会一笔勾销。
- `store.retry_status(thread, rev=None)` 只查询，不会唤醒任务。首次领取前返回 `None`。传入版本号能查之前的问题。`retry_at` 是下一次可领取的时间，`retries` 是已安排的延时次数。每条 `deferred` 事件的 `details` 里还留着工具名、阶段和时间。撤回或追问都会让旧的唤醒安排失效。
- 到了截止时间才重试已经来不及。进程检查租约或再次扫描队列时才会记录超时，后台没有常驻计时器。其他失败原因有重试次数用尽（`retry_limit`）、未开启重试（`retry_disabled`）和崩溃次数用尽（`attempts_exhausted`）。失败时，本地发件箱只记录失败消息和原因，原本拟好的答复会被丢弃。
- 升级前先停掉旧版进程。重新打开数据库时会自动建表，回执、消息、已完成的步骤和已保存的重试规则都保留。旧任务没有记录当时的网关配置，请让配置正确的进程第一次接手。它提供的指纹会从这次领取起生效。
