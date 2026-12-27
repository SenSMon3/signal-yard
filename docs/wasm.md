# Does day 14 count?

[简体中文](wasm.zh-CN.md) · [Merchant rule](../examples/return-window.wat) · [Tests](../tests/test_wasm.py)

The [read-only check](runner.md) finds the number of days in the handbook. A second check lets a merchant spell out whether the last day counts. The [dispatch experiment](../lab/dispatch_flow.py) stops if the two decisions disagree. Neither check can issue a label.

Run the following from a checkout with Python 3.11+.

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

Change `i32.le_u` to `i32.lt_u` in a local copy of the example. Run it again. Day 14 now fails too.

## What a rule can do

The host selects one reviewed WebAssembly binary. The module must export exactly one function, `allow(i32, i32) -> i32`. It receives the age in days (0–100,000) and the return window (1–9,999). Only 0 and 1 count as decisions. The module gets neither the order number nor the conversation.

Each call starts with a fresh store. The host rejects all imports, supplies no WASI bindings and allows no linear memory or tables. It checks the binary size before compilation (16 KiB), caps the guest stack at 64 KiB and budgets 10,000 units of fuel across initialization and execution. The [Wasmtime Python API](https://bytecodealliance.github.io/wasmtime-py/) documents `Store.set_limits` and `Store.set_fuel`.

## Handling failures

Catch `WasmError` and use its `code` for logs. Keep the order on hold if the check fails. A successful `False` is a policy decision.

| Code | What to check |
| --- | --- |
| `unavailable`, `runtime` | The optional Wasmtime installation or the host runtime |
| `invalid`, `module` | Argument types, ranges and binary format |
| `imports`, `signature`, `result` | The module interface and returned integer |
| `limit`, `fuel`, `stack`, `trap` | Module size, resource limits or execution failure |

Wasmtime compiles the binary inside the host process. Fuel covers guest execution only. Compilation time and total host memory have no hard cap here. Keep model output, customer uploads and unreviewed modules out of this interface.
