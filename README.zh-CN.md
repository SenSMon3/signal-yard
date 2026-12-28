# Signal Yard

Signal Yard 是用 Python 写的 Agent 运行时。任务进度保存在 SQLite 里，进程重启后能接着跑。自带的两个 worker，一个查本地文件、给出原文和行号，另一个给 [Triage Desk](https://github.com/SenSMon3/triage-desk/blob/main/README.zh-CN.md) 初审退货申请。

[English](README.md) · [使用示例](docs/walkthrough.zh-CN.md) · [重试演示](https://sensmon3.github.io/signal-yard/shift/?lang=zh) · [店铺退货](https://sensmon3.github.io/triage-desk/returns/?lang=zh&view=shop)

## 快速开始

需要 Python 3.11 或更高版本。默认用本地文本搜索，不用配置模型或 API 密钥。

```sh
git clone https://github.com/SenSMon3/signal-yard.git
cd signal-yard
python -m pip install .

signal-yard open issue-42 "Where is MAX_FILE_BYTES defined?"
signal-yard work --root signal_yard
signal-yard outbox --thread issue-42
```

在回复的 `details.citations` 里可以看到 [workspace.py 第 19 行](signal_yard/workspace.py#L19)。

```json
{"path": "workspace.py", "line": 19, "quote": "MAX_FILE_BYTES = 128 * 1024"}
```

## 持续处理新问题

运行 `signal-yard work --root ./src --watch`，让 worker 持续监听队列。默认数据库是 `.yard/inbox.sqlite`。

如果你用 `signal-yard reply` 补充了问题，正在处理上一版问题的 worker 会丢弃旧答案。回复保存在本地，不会自动发到 GitHub。

需要模型时，给 `work` 传入 `--endpoint` 和 `--model`。服务端需要兼容 Chat Completions 接口。详见[模型设置](docs/walkthrough.zh-CN.md)和[重试规则](docs/defer.zh-CN.md)。

## 在退货工单里怎么用

店铺给了 14 天退货期。买家第 14 天晚上提交申请，第二天早上才轮到这单。Triage Desk 在提交时就记下了签收天数，初审仍按第 14 天算。

如果买家写的是“物流显示已签收，家里没收到快递”，即使还在退货期内，客服也会先看到核实签收凭证的提醒。买家中途撤销申请，迟到的初审结果就作废。

[这段实录](https://sensmon3.github.io/demos/?lang=zh&film=shop)演示了另一笔退货。仓库验完货，客服申请退款，店铺却没回消息。查原支付单的是 Triage Desk，负责初审的 worker 拿不到店铺密钥。

[运行整套系统](https://github.com/SenSMon3/triage-desk/blob/main/README.zh-CN.md) · [单独配置初审进程](docs/aftercare.zh-CN.md)

## 参考资料

[工具执行](docs/runner.zh-CN.md) · [MCP](docs/mcp.zh-CN.md) · [部署](OPERATIONS.md) · [参与开发](CONTRIBUTING.md)

任务调度参考了 [Superagent 的执行模型](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md)。

## 许可

[PolyForm Noncommercial 1.0.0](LICENSE.md) · [版权声明](NOTICE)
