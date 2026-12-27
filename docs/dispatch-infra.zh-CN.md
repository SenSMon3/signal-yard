# 两笔退货申请，各提交了两次

[English](dispatch-infra.md) · [实验代码](../lab/dispatch_infra.py)

一位客户签收了 12 天，另一位签收了 21 天。两人都想要退货面单，
没等到回复，又点了一遍。后台应该收到几份活？

[队列](https://github.com/SenSMon3/redis-inference-queue)收到四次 HTTP 请求。
每笔订单第二次提交都拿到原来的任务编号，Redis Streams 里只有两个任务。
这时候才启动 TypeScript worker。它通过
[Model Ferry](https://github.com/SenSMon3/model-ferry) 发出两次请求，
后面的 [Batch Lane](https://github.com/SenSMon3/batch-lane) 可以一次处理两行。

本机用脚本扮演模型，只认这两句提问。它建议调用 `eligibility`，
把签收天数带给工具。下面的命令跑到这里就停。能不能退还得看政策，
这一步不会打印面单。

## 在本机跑一次

把上面三个仓库和 Signal Yard 放在同一级目录，先确认代码来源可信。
准备 Python 3.11 或更新版本、新虚拟环境、Node.js 24 和 Redis 7 以上版本。
在终端里要能直接调用 `redis-server`。Windows 用户可以把整套环境装在 WSL 里。
进入 Signal Yard 目录后运行以下命令。

```sh
python -m pip install ../model-ferry ../batch-lane
npm --prefix ../redis-inference-queue ci
python -m lab.dispatch_infra ..
```

脚本在临时目录启动单独的 Redis，随机设置密码，关闭持久化。
服务只监听本机回环地址，结束时会清理子进程。不需要模型密钥，
也不会读取已有的 `REDIS_URL`。

```json
{
  "submissions": 4,
  "jobs": 2,
  "provider_calls": 2,
  "batches": [2],
  "decisions": [
    {"name": "eligibility", "age_days": 12},
    {"name": "eligibility", "age_days": 21}
  ]
}
```

## 看看两行有没有合成一批

`[2]` 表示两笔请求凑成了一批。第一笔最多等一秒，第二笔来得晚就会看到
`[1, 1]`。这里记录实际分批结果，不能用来推算模型吞吐量。

程序会核对任务编号、每个任务的事件顺序、网关接收的请求数和完成的行数。
哪怕这些数字都对了，只要两笔订单的签收天数串了，程序也会在调用工具前停下。
[离线测试](../tests/test_dispatch_infra.py)还覆盖了多出来的参数、意外重试和积压的任务。
