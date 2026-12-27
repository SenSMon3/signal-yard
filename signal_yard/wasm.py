"""Optional, import-free WebAssembly rules for return eligibility."""

MAX_MODULE_BYTES = 16 * 1024
FUEL = 10_000
STACK_BYTES = 64 * 1024
_MAGIC = b"\0asm\x01\0\0\0"


class WasmError(ValueError):
    """The caller must stop on errors. A valid negative decision returns False."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _runtime():
    try:
        import wasmtime

        return wasmtime
    except (ImportError, OSError, RuntimeError):
        pass
    raise WasmError("unavailable")


def _engine(wt):
    config = wt.Config()
    config.consume_fuel = True
    config.max_wasm_stack = STACK_BYTES
    config.wasm_threads = False
    config.wasm_multi_memory = False
    config.wasm_memory64 = False
    config.wasm_gc = False
    config.wasm_relaxed_simd = False
    config.wasm_simd = False
    config.parallel_compilation = False
    config.cranelift_opt_level = "none"
    return wt.Engine(config)


def _check_interface(wt, compiled):
    if compiled.imports:
        raise WasmError("imports")
    exports = compiled.exports
    if len(exports) != 1 or exports[0].name != "allow":
        raise WasmError("signature")
    sig = exports[0].type
    i32 = wt.ValType.i32()
    if not isinstance(sig, wt.FuncType) or sig.params != [i32, i32] or sig.results != [i32]:
        raise WasmError("signature")


def evaluate(module: bytes, age_days: int, window_days: int) -> bool:
    """Evaluate one reviewed binary module. The caller owns module selection."""
    if (
        type(module) is not bytes
        or type(age_days) is not int
        or not 0 <= age_days <= 100_000
        or type(window_days) is not int
        or not 1 <= window_days <= 9999
    ):
        raise WasmError("invalid")
    if len(module) > MAX_MODULE_BYTES:
        raise WasmError("limit")
    # Wasmtime also accepts text through its Module constructor. Only accept
    # core v1 binaries here. No text translation or native artifact loading.
    if not module.startswith(_MAGIC):
        raise WasmError("module")

    wt = _runtime()
    reason = "runtime"
    try:
        with _engine(wt) as engine:
            reason = "module"
            with wt.Module(engine, module) as compiled, wt.Store(engine) as store:
                _check_interface(wt, compiled)
                store.set_limits(memory_size=0, table_elements=0, instances=1, tables=0, memories=0)
                # Instantiation can execute a start function. Charge it too.
                store.set_fuel(FUEL)
                reason = "limit"
                instance = wt.Instance(store, compiled, [])
                reason = "runtime"
                result = instance.exports(store)["allow"](store, age_days, window_days)
                if type(result) is not int or result not in (0, 1):
                    raise WasmError("result")
                return bool(result)
    except WasmError:
        raise
    except wt.Trap as trap:
        reason = {
            wt.TrapCode.OUT_OF_FUEL: "fuel",
            wt.TrapCode.STACK_OVERFLOW: "stack",
        }.get(trap.trap_code, "trap")
    except wt.WasmtimeError:
        pass
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        reason = "runtime"
    # Keep plugin names, host paths and compiler traces out of the result.
    raise WasmError(reason)
