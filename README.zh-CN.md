# Signal Yard

模型网关让你等 8 秒。只有一个 worker，下一条消息也得跟着等吗？

Signal Yard 是个用 Python 写的 Agent Harness。它把对话、工具查到的结果和下次重试时间记在 SQLite 里。等网关的工夫，worker 可以先接别的活。原来的进程退出了，换一个也能接着做。

[English](README.md) · [夜班调度](https://sensmon3.github.io/signal-yard/shift/?lang=zh) · [技能盲测](https://sensmon3.github.io/signal-yard/shift/?lang=zh&view=skills) · [退货工作台](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh)

[![橙色的 A17 被限流，绿色的 B04 先到站。把总时限从 12 秒改成 8 秒再看一次。](docs/shift/night.zh-CN.gif)](https://sensmon3.github.io/signal-yard/shift/?lang=zh)

## 把时限从 12 秒改成 8 秒

装了 Python 3.11 或更新版本就能跑。演练在本机起一个 HTTP 服务，按脚本回复，用临时 SQLite 库记下每一步。时钟可以快进，不用等满 8 秒，也不用配密钥。

```sh
git clone https://github.com/SenSMon3/signal-yard.git
cd signal-yard
python -m signal_yard drill --lang zh
```

- **第 0 秒**，A17 问分享链接还能用多久。网关返回 429，让它 8 秒后再来。
- **第 1 秒**，B04 问 webhook 最多发几次。worker 从[这行代码](signal_yard/fixture/webhooks.py#L3)查到，算上第一次，一共 3 次。
- **第 8 秒**，另一个 worker 接手 A17。链接本来能用 24 小时，可文件再过 6 小时就删了。[两个期限取较早的那个](signal_yard/fixture/exports.py#L5-L10)，所以答案是 6 小时。

[把时限改成 8 秒](https://sensmon3.github.io/signal-yard/shift/?lang=zh&budget=8)，A17 还会重试吗？第一次收到 429 就能确定，等到可以重试时，工单已经到期了。

```sh
python -m signal_yard drill --lang zh --budget 8
python -m signal_yard drill --lang zh --event cancel
python -m signal_yard drill --lang zh --trace-json shift.json
```

[20 条回放](docs/gateway.zh-CN.md)里还有接手晚了、连续两次 503、凭据被拒等情况。想看进程真的中断，跑 `python -m lab.contenders`。[这次实测](docs/contenders.zh-CN.md)一共 12 单，1 单撤回，一个进程刚写完检查点就退出了。剩下 11 单各有一条本地答复，没有重复。

## “登录密码明天到期，在哪里改？”

一个技能管分享链接，另一个管请求重试。这个问题，哪个都帮不上。

Qwen2.5 0.5B 选了 `link-expiry`。把技能清单和输出约束里的候选值一起倒过来，它又选了 `retry-budget`。[点这里，自己换一下顺序。](https://sensmon3.github.io/signal-yard/shift/?lang=zh&view=skills&sample=zhPwd)

[这 24 道中英文题](docs/skill-eval.zh-CN.md)跑了三遍。只给技能名，答对 12 道。加上描述，答对 14 道。交换顺序后，只对了 8 道。这里只测了一个小模型，题目也是固定的。

```sh
python -m signal_yard skills
python -m signal_yard skills link-expiry
python -m lab.skill_eval
```

所以[技能选择器](docs/skills.zh-CN.md)只推荐名字和版本。要不要用，由你决定。哪些工具能调、引用的代码还在不在，由宿主检查。开启重试或挂上技能后，配置不同的模型、接口或技能版本都不能接走这轮任务。

## 再试三件事

- [“刚才问的是链接。”](https://sensmon3.github.io/signal-yard/?lang=zh&run=redirect&step=15) 旧问题可以查完，发件箱里只会留下新问题的答复。
- [“刚才那张面单打出来了吗？”](https://sensmon3.github.io/signal-yard/dispatch/?lang=zh&step=lost) 打印机收到了任务，回执却丢了。换一台记不住请求编号的打印机，再决定要不要重发。[六个项目怎么处理同一笔退货](docs/dispatch.zh-CN.md)。
- [“24 小时是从哪儿查到的？”](docs/walkthrough.zh-CN.md) 从本地代码找依据、导入评论、接入自己的模型。引文能逐字对上，结论仍有可能算错。

## 装到自己的环境里

```sh
python -m pip install .
signal-yard ask --root signal_yard/fixture "How many attempts do webhooks get?"
```

核心功能只用标准库。文件读取器会拒绝硬链接，用 uv 安装时请运行 `uv pip install --link-mode copy .`。想导出二进制链路，先装 `python -m pip install ".[trace]"`，再跑 `signal-yard drill --otlp shift.pb`。

| 想看哪部分 | 对应文档 |
| --- | --- |
| 进程退出后怎么接手 | [重试与租约](docs/defer.zh-CN.md) · [记忆](docs/memory.zh-CN.md) · [工具子进程](docs/runner.zh-CN.md) |
| 和其他服务怎么配合 | [MCP](docs/mcp.zh-CN.md) · [Redis 队列与模型网关](docs/dispatch-infra.zh-CN.md) · [Wasmtime](docs/wasm.zh-CN.md) |
| 如何测试和部署 | [运行限制](OPERATIONS.md) · [复现并发问题](CONTRIBUTING.md) · [确认流程](docs/confirmation.zh-CN.md) |

路由和执行分开的做法参考了 [DeepSeek 的 Superagent 原型](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md)。Signal Yard 可以独立运行。

[PolyForm Noncommercial 1.0.0](LICENSE.md) · [许可范围和署名](NOTICE)
