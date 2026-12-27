"""Read a small, explicit two-deadline rule without loading the target module."""

import ast
import re

_UNIT = {"weeks": 604800, "days": 86400, "hours": 3600, "minutes": 60, "seconds": 1}
_FILE = re.compile(r"(created|uploaded|generated|exported)(_at)?$")
_LINK = re.compile(r"(shared|linked|issued)(_at)?$")


def _duration(call: ast.expr) -> int | None:
    if not (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "timedelta"
        and not call.args
    ):
        return None
    total = 0
    seen = set()
    for kw in call.keywords:
        if (
            kw.arg not in _UNIT
            or kw.arg in seen
            or not isinstance(kw.value, ast.Constant)
            or type(kw.value.value) is not int
            or not 0 <= kw.value.value <= 10**8
        ):
            return None
        total += kw.value.value * _UNIT[kw.arg]
        seen.add(kw.arg)
    return total if total else None


def _operands(fn: ast.FunctionDef) -> dict[str, str] | None:
    params = fn.args
    if (
        fn.decorator_list
        or fn.name in {"min", "timedelta"}
        or len(fn.body) != 1
        or len(params.args) != 2
        or params.posonlyargs
        or params.kwonlyargs
        or params.vararg
        or params.kwarg
        or params.defaults
    ):
        return None
    annotations = [fn.returns, *(arg.annotation for arg in params.args)]
    if any(
        annotation and not (isinstance(annotation, ast.Name) and annotation.id == "datetime")
        for annotation in annotations
    ):
        return None
    names = {arg.arg for arg in params.args}
    if len(names) != 2 or not isinstance(fn.body[0], ast.Return):
        return None
    call = fn.body[0].value
    if not (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "min"
        and len(call.args) == 2
        and not call.keywords
    ):
        return None
    mapping = {}
    for arg in call.args:
        if not (
            isinstance(arg, ast.BinOp)
            and isinstance(arg.op, ast.Add)
            and isinstance(arg.left, ast.Name)
            and arg.left.id in names
            and isinstance(arg.right, ast.Name)
            and arg.right.id not in names
        ):
            return None
        if _FILE.fullmatch(arg.left.id):
            mapping["file"] = arg.right.id
        if _LINK.fullmatch(arg.left.id):
            mapping["link"] = arg.right.id
    return mapping if len(mapping) == 2 else None


def inspect_rule(path: str, lines: list[str]) -> dict | None:
    """Recognize the straight-line rule, rejecting ambiguous bindings and dynamic code.

    None means unrelated. A candidate that cannot be read confidently must block
    selection of any other rule until the user narrows the scope.
    """
    source = "\n".join(lines)
    if "timedelta" not in source or not re.search(r"\b(?:min|max)\s*\(", source):
        return None
    unknown = {"reason": "unsupported"}
    if len(source) > 16384 or any(len(line) > 500 for line in lines):
        return unknown
    try:
        body = ast.parse(source).body
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return unknown
    constants = {}
    rule = None
    imported = False
    for node in body:
        if _is_docstring(node):
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "datetime" and not node.level:
            if any(
                name.asname or name.name not in {"datetime", "timedelta"} for name in node.names
            ):
                return unknown
            imported |= any(name.name == "timedelta" for name in node.names)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = node.targets[0]
            seconds = _duration(node.value)
            if (
                not isinstance(name, ast.Name)
                or not imported
                or seconds is None
                or name.id in {"min", "timedelta", "datetime"}
                or name.id in constants
                or node.lineno != node.end_lineno
            ):
                return unknown
            constants[name.id] = (seconds, node.lineno)
        elif isinstance(node, ast.FunctionDef) and rule is None:
            rule = node
        else:
            return unknown

    if not rule or rule.name in constants:
        return unknown
    operands = _operands(rule)
    if not operands or not set(operands.values()) <= constants.keys():
        return unknown
    expr = rule.body[0]
    if expr.lineno != expr.end_lineno:
        return unknown
    parent, parent_line = constants[operands["file"]]
    link, link_line = constants[operands["link"]]
    return {
        "file_ttl": parent,
        "link_ttl": link,
        "citations": [
            {"path": path, "line": n, "quote": lines[n - 1].strip()}
            for n in dict.fromkeys((parent_line, link_line, expr.lineno))
        ],
    }


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )
