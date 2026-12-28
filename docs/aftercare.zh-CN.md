# 用 Signal Yard 初审退货申请

[English](aftercare.md) · [安装整套售后系统](https://github.com/SenSMon3/triage-desk/blob/main/README.zh-CN.md) · [在线试用](https://sensmon3.github.io/triage-desk/returns/?lang=zh&view=shop) · [安装版实录](https://sensmon3.github.io/demos/?lang=zh&film=shop)

店铺支持签收后 14 天内退货。买家在第 14 天申请退一个包，理由是买错了。Signal Yard 会核对日期，引用店铺条款，给客服一份回复草稿。如果买家还提到拉链坏了，客服会看到一条核实质量问题的提醒。

初审结果和回复草稿只给客服看。客服决定是否同意退货。普通店铺在原支付渠道退款后，回到 Triage Desk 登记凭证。在 [Vendure 沙箱](https://github.com/SenSMon3/triage-desk/blob/main/deploy/README.zh-CN.md#用-vendure-试一笔退款)里，Triage Desk 会核对退件运单，等客服验货，再查测试退款记录。Signal Yard 拿不到店铺密钥和买家查询码。

沙箱只用本地规则，不读取环境里的模型配置。在线演示用的是同一套规则导出的副本和示例订单。实际的初审进程在安装版里运行。

## 单独启动 worker

Triage Desk 的整套安装包会启动 worker。想把两个进程分开运行时，先在工单台开启售后功能，再把同一个 `AFTERCARE_WORKER_TOKEN` 通过环境变量交给 worker。客服密钥只留在工单台。

在 Signal Yard 仓库根目录执行以下命令。需要 Python 3.11 或更高版本。

~~~sh
python -m pip install .
export AFTERCARE_DESK_URL=http://127.0.0.1:8313
export AFTERCARE_DATA_DIR="$HOME/.yard-returns"
export AFTERCARE_POLICY="$PWD/signal_yard/handbook/returns.md"
python -m signal_yard.aftercare --check
python -m signal_yard.aftercare --once
~~~

`--check` 在本机检查 SQLite 和店铺条款，不会连接工单台，也就无法验证密钥是否匹配。`--once` 最多取一单。要持续接单，运行 `python -m signal_yard.aftercare`。空闲时默认每秒查一次，传入 `--poll 3` 可改为每三秒一次。

如果工单台在另一台机器上，使用 HTTPS。HTTP 只接受本机回环地址。地址写到主机和端口为止，省略 `/api`。密钥和参数都不要放进地址。客户端直接连接工单台，遇到重定向会停下。

## 设置店铺退货期

未设置 `AFTERCARE_POLICY` 时，worker 使用[随包提供的 14 天条款](../signal_yard/handbook/returns.md)。正式使用时，建议单独保存一份 UTF-8 文件。假设店铺的退货期是 30 天，文件内容如下。

~~~text
# Returns

Returns accepted within 30 days of delivery.
~~~

只改数字，范围是 1 到 3650。[条款读取程序](../signal_yard/_worker.py)只识别这一句英文，可以加上 `# Returns` 标题和空行。请使用普通的 `.md` 或 `.txt` 文件，避免软链接或硬链接。如果文件打不开、写了两条规则或格式不符，worker 会报告失败。工单台重试次数有限，仍未解决的申请会留给客服处理。

工单台在提交申请时就记下买家签收了几天，排队过夜也不会多算一天。条款按初审时的文件读取。准备修改政策时，先处理完适用旧政策的申请。

| 申请情况 | 初审结果 |
| --- | --- |
| 普通可退商品，买家改变主意，在最后一天提出申请 | 建议同意，等客服确认 |
| 已超过退货期，或商品不适用常规退货 | 请客服核对例外条款 |
| 商品破损、发错货、诉求不明，或备注与所选理由冲突 | 请客服核实具体情况 |
| “物流显示已签收，家里没收到快递。” | 核对发货运单和签收凭证，先别让买家寄回 |
| “后台写着已退款，但我还没收到退款。” | 先查原支付单和退款流水，避免重复退款 |

买家选了“不想要了”，留言却是上面这两种情况，程序也会交给客服核实。退货期仍按订单上的签收日期计算。买家有没有拿到包裹、钱有没有到账，要另外查。

`eligible` 只表示申请是否在期限内。签收三天就发现商品损坏时，结果可以同时是 `eligible: true` 和 `decision: MANUAL_REVIEW`。

## 按需启用模型

默认在本机根据退货理由和中英文关键词筛查。要让模型进一步判断剩余留言，请同时设置 `AFTERCARE_MODEL_URL` 和 `AFTERCARE_MODEL`。前者是完整的 Chat Completions 接口地址，后者是模型名。接口需要密钥时，使用独立的 `AFTERCARE_MODEL_KEY`。

启用后，模型服务会收到买家的留言原文。留言里可能有个人信息。请求还包含分类说明和四条固定示例。程序不会额外附上订单编号、商品详情、条款文件或工单台密钥。留言必须留在本机时，请保留默认设置。

[分类程序](../signal_yard/_return_intake.py)只接受一个标签和一段能在留言中找到的原文。即使摘录无误，模型也可能分错类。模型可以提醒客服多看一眼普通退货申请。遇到超期、质量问题等需要复核的情况，模型无权放行，也不能改期限或代写回复。接口不可用或返回格式有误时，程序回到本地规则。`source` 记录本次分类用了哪种方式。

用本机的 Qwen2.5 0.5B 测试时，有一条英文留言说插头通电几秒就冒烟了，模型却判成了发错货。现在发现“冒烟”或 “smoking” 这类描述，程序会跳过模型，直接提示客服核实安全问题。[回归测试](../tests/test_aftercare.py)里保留了这条留言。关键词能覆盖的说法有限，客服还要看买家原话和后续补充。

## 排查中断和重试

| worker 输出 | 对应状态 |
| --- | --- |
| `idle` | 暂时没有待处理的申请。 |
| `completed` | 工单台已收到初审结果，客服可以复核。 |
| `stale` | 这次领取已失效。检查买家是否取消、客服是否接手，或任务是否已重新分配。 |
| `failed` | 已向工单台报告失败。运行 `--check`，检查店铺条款和本地数据目录。 |

worker [只领取当前申请对应的本地任务](../signal_yard/runtime.py)。进程意外退出后，工单台会在租约到期后重新分配任务。新进程可以接着之前的检查往下做，也可以取回已经生成的结果，换用新租约提交。如果提交后没收到回执，worker 会原样重发一次。工单台拒绝过期租约后，worker 停止处理这一单。

把 `aftercare.sqlite` 放在限制访问的本地磁盘上。它保存任务指纹、分类结果、条款摘录、回复草稿和工具执行记录，不保存留言原文或租约值。文件会随业务量增长。需要归档时，先处理完待初审的申请，停止所有 worker，归档整个 worker 数据目录，再从空目录启动。工单台的订单和售后数据库要保留。每个本地库都与条款所在目录绑定，将条款迁移到其他目录时也需要新的 worker 库。

[回归测试](../tests/test_aftercare.py)覆盖了保存检查结果后进程突然退出、提交成功但回执丢失、买家取消后重新申请等情况。
