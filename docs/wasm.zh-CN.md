# 最后一天算不算？

[English](wasm.md) · [商家规则](../examples/return-window.wat) · [测试](../tests/test_wasm.py)

[只读工具](runner.zh-CN.md)从手册里查出退货期限。商家还可以提供一条独立规则，明确最后一天算不算。两边结论不一致时，[面单实验](../lab/dispatch_flow.py)会停下。两项检查都没有打印权限。

在仓库根目录用 Python 3.11 或更新版本安装可选依赖，运行测试。

```sh
python -m pip install ".[wasm]"
python -m unittest discover -s tests -p test_wasm.py -v
```

```python
from pathlib import Path

import wasmtime

from signal_yard.wasm import evaluate

source = Path("examples/return-window.wat").read_bytes()
rule = bytes(wasmtime.wat2wasm(source))
print(evaluate(rule, age_days=14, window_days=14))  # True
print(evaluate(rule, age_days=15, window_days=14))  # False
```

复制一份示例，把 `i32.le_u` 改成 `i32.lt_u`，再用这份文件跑一次。第 14 天也会判为超期。

## 规则能拿到什么

宿主选择一个审核过的 WebAssembly 二进制模块。模块只能导出 `allow(i32, i32) -> i32` 这一个函数。输入是签收天数（0 到 100,000）和退货期限（1 到 9,999），输出只接受 0 和 1。订单号和聊天记录留在宿主。

每次调用都新建一个 Store。宿主拒绝所有导入，不提供 WASI，也不允许模块创建线性内存或表。编译前限制模块大小为 16 KiB，运行时的 WebAssembly 栈上限为 64 KiB，初始化和函数调用共用 10,000 个燃料单位。具体接口见 [Wasmtime Python 文档](https://bytecodealliance.github.io/wasmtime-py/)中的 `Store.set_limits` 和 `Store.set_fuel`。

## 检查失败时

返回 `False` 表示商家规则判定超期。抛出 `WasmError` 表示检查没有完成，此时应暂停处理订单。记日志时可取异常的 `code` 字段。

| 错误码 | 排查方向 |
| --- | --- |
| `unavailable`、`runtime` | Wasmtime 安装或宿主环境 |
| `invalid`、`module` | 参数、天数范围和模块格式 |
| `imports`、`signature`、`result` | 模块接口和返回值 |
| `limit`、`fuel`、`stack`、`trap` | 模块大小、资源上限或执行错误 |

Wasmtime 在宿主进程里编译模块。燃料只限制模块执行，编译耗时和整个宿主进程的内存都没有硬上限。这里只接收审核过的本地规则。不要把模型生成的代码或客户上传的文件直接传给它。
