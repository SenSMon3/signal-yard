"""Policy boundaries and guest limits, with optional Wasmtime integration."""

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from signal_yard.wasm import MAX_MODULE_BYTES, WasmError, evaluate

HEADER = b"\0asm\x01\0\0\0"
SOURCE = Path(__file__).resolve().parents[1] / "examples" / "return-window.wat"


class InputTests(unittest.TestCase):
    def rejected(self, code, module, age=12, window=14):
        with self.assertRaises(WasmError) as caught:
            evaluate(module, age, window)
        self.assertEqual(caught.exception.args, (code,))
        self.assertEqual(vars(caught.exception), {"code": code})
        self.assertIsNone(caught.exception.__context__)

    def test_rejects_bad_binary_and_bounds_before_loading_runtime(self):
        with patch("signal_yard.wasm._runtime") as runtime:
            for value in (None, "rule.wasm", bytearray(HEADER), 8):
                self.rejected("invalid", value)
            self.rejected("module", SOURCE.read_bytes())
            self.rejected("module", b"")
            self.rejected("module", b"\0asm\r\0\x01\0")
            self.rejected("limit", HEADER.ljust(MAX_MODULE_BYTES + 1, b"\0"))
            for age in (True, -1, 100_001, "12", 12.0, 2**32 + 12):
                self.rejected("invalid", HEADER, age=age)
            for window in (False, 0, 10_000, None, 3.5):
                self.rejected("invalid", HEADER, window=window)
            runtime.assert_not_called()

    def test_missing_extra_is_not_a_negative_decision(self):
        with patch.dict(sys.modules, {"wasmtime": None}):
            self.rejected("unavailable", HEADER)


@unittest.skipUnless(importlib.util.find_spec("wasmtime"), "install the wasm extra")
class WasmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import wasmtime

        cls.wat = staticmethod(lambda source: bytes(wasmtime.wat2wasm(source)))
        cls.merchant = cls.wat(SOURCE.read_bytes())

    def binary(self, body, declarations=""):
        return self.wat(
            f'(module {declarations} (func (export "allow") (param i32 i32) (result i32) {body}))'
        )

    def rejected(self, code, module):
        with self.assertRaises(WasmError) as caught:
            evaluate(module, 12, 14)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.args, (code,))
        self.assertIsNone(caught.exception.__context__)

    def test_inclusive_last_day_and_policy_change(self):
        cases = (
            (0, 1, True),
            (14, 14, True),
            (15, 14, False),
            (15, 30, True),
            (100000, 9999, False),
        )
        for age, window, expected in cases:
            self.assertIs(evaluate(self.merchant, age, window), expected)

    def test_host_chooses_the_module(self):
        exclusive = self.binary("local.get 0 local.get 1 i32.lt_u")
        self.assertFalse(evaluate(exclusive, 14, 14))
        self.assertTrue(evaluate(self.merchant, 14, 14))

    def test_imports_are_rejected_before_start_even_when_unused(self):
        for owner, method in (("wasi_snapshot_preview1", "fd_write"), ("desk", "private-marker")):
            declaration = (
                f'(import "{owner}" "{method}" (func)) (func $start unreachable)(start $start)'
            )
            self.rejected("imports", self.binary("i32.const 1", declaration))

    def test_requires_only_one_export_with_the_exact_signature(self):
        for module in (
            "(module)",
            '(module (func (export "other") (param i32 i32) (result i32) i32.const 1))',
            '(module (func (export "allow") (param i64 i32) (result i32) i32.const 1))',
            '(module (func (export "allow") (param i32 i32) (result f32) f32.const 1))',
            '(module (func (export "allow") (param i32 i32)))',
            '(module (global (export "allow") i32 (i32.const 1)))',
        ):
            self.rejected("signature", self.wat(module))
        self.rejected("signature", self.binary("i32.const 1", '(func (export "another"))'))

    def test_no_memory_or_tables_even_with_zero_initial_size(self):
        for resource in ("(memory 0)", "(memory 1)", "(table 0 funcref)", "(table 1 funcref)"):
            self.rejected("limit", self.binary("i32.const 1", resource))

    def test_fuel_applies_to_instantiation_and_calls(self):
        self.rejected("fuel", self.binary("loop br 0 end i32.const 1"))
        self.rejected("fuel", self.binary("i32.const 1", "(func $spin loop br 0 end)(start $spin)"))
        self.assertTrue(evaluate(self.merchant, 12, 14))

    def test_stack_guard_and_other_traps_fail_closed(self):
        self.rejected("stack", self.binary("call $deep i32.const 1", "(func $deep call $deep)"))
        self.rejected("trap", self.binary("unreachable"))

    def test_invalid_module_and_out_of_domain_results_are_errors(self):
        self.rejected("module", HEADER + b"\xff")
        for number in (-1, 2, 42):
            self.rejected("result", self.binary(f"i32.const {number}"))

    def test_no_mutable_state_survives_a_call(self):
        module = self.binary(
            "global.get $flag i32.const 0 global.set $flag",
            "(global $flag (mut i32) (i32.const 1))",
        )
        self.assertTrue(evaluate(module, 1, 1))
        self.assertTrue(evaluate(module, 1, 1))
