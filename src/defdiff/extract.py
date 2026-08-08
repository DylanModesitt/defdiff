"""Extract call and branch structure from Python source.

Source is parsed without importing it, which permits analysis of arbitrary
Git revisions. For each function, AST analysis records the signature,
qualified name, and ordered call and branch steps.
"""

from __future__ import annotations

import ast
import builtins

from .model import (
    ClassInfo,
    FuncDef,
    Module,
    RawBranch,
    RawCall,
    RawStep,
    Signature,
    TypeEvent,
)

_BUILTINS = frozenset(dir(builtins))


def module_name_for_path(path: str) -> tuple[str, bool]:
    """Return the dotted module name and package flag for a repository path."""
    parts = path.removesuffix(".py").split("/")
    if parts and parts[0] == "src":
        parts = parts[1:]
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return ".".join(parts), is_package


def extract_module(name: str, path: str, source: str, *, is_package: bool = False) -> Module:
    tree = ast.parse(source)
    mod = Module(name=name, path=path, is_package=is_package)
    _walk_scope(tree.body, mod, prefix="", cls=None)
    return mod


def format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> Signature:
    a = node.args
    bits: list[str] = []

    positional = [*a.posonlyargs, *a.args]
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(a.defaults))
    defaults.extend(a.defaults)

    for arg, default in zip(positional, defaults, strict=True):
        bits.append(_format_arg(arg, default))
        if a.posonlyargs and arg is a.posonlyargs[-1]:
            bits.append("/")

    if a.vararg is not None:
        bits.append("*" + _format_arg(a.vararg, None))
    elif a.kwonlyargs:
        bits.append("*")

    for arg, default in zip(a.kwonlyargs, a.kw_defaults, strict=True):
        bits.append(_format_arg(arg, default))

    if a.kwarg is not None:
        bits.append("**" + _format_arg(a.kwarg, None))

    type_params = ""
    if node.type_params:
        type_params = "[" + ", ".join(ast.unparse(tp) for tp in node.type_params) + "]"

    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    prefix = f"{kw} {node.name}{type_params}"
    text = f"{prefix}({', '.join(bits)}){ret}"
    decorators = tuple(f"@{ast.unparse(d)}" for d in node.decorator_list)
    return Signature(text=text, decorators=decorators, prefix=prefix, params=tuple(bits), ret=ret)


def _format_arg(arg: ast.arg, default: ast.expr | None) -> str:
    out = arg.arg
    if arg.annotation is not None:
        out += f": {ast.unparse(arg.annotation)}"
        if default is not None:
            out += f" = {ast.unparse(default)}"
    elif default is not None:
        out += f"={ast.unparse(default)}"
    return out


def _walk_scope(body: list[ast.stmt], mod: Module, prefix: str, cls: str | None) -> None:
    """Collect definitions, imports, and ``__all__`` from a module or class body."""
    for stmt in body:
        match stmt:
            case ast.Import():
                for alias in stmt.names:
                    if alias.asname:
                        mod.imports[alias.asname] = alias.name
                    else:
                        head = alias.name.split(".")[0]
                        mod.imports[head] = head
            case ast.ImportFrom():
                base = _resolve_import_base(mod, stmt)
                for alias in stmt.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    mod.imports[bound] = f"{base}.{alias.name}" if base else alias.name
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                _collect_func(stmt, mod, prefix, cls)
            case ast.ClassDef():
                _collect_class(stmt, mod, prefix)
            case ast.Assign(targets=[ast.Name(id="__all__")], value=value) if cls is None:
                names = _string_list(value)
                if names is not None:
                    mod.dunder_all = frozenset(names)
            case ast.If():
                # Include imports and definitions under TYPE_CHECKING and
                # version guards.
                _walk_scope(stmt.body, mod, prefix, cls)
                _walk_scope(stmt.orelse, mod, prefix, cls)
            case ast.Try() | ast.TryStar():
                # Include definitions and imports under optional dependency guards.
                _walk_scope(stmt.body, mod, prefix, cls)
                for handler in stmt.handlers:
                    _walk_scope(handler.body, mod, prefix, cls)
                _walk_scope(stmt.orelse, mod, prefix, cls)
                _walk_scope(stmt.finalbody, mod, prefix, cls)
            case _:
                pass


def _resolve_import_base(mod: Module, stmt: ast.ImportFrom) -> str:
    if stmt.level == 0:
        return stmt.module or ""
    # For a relative import, level 1 refers to the containing package.
    parts = mod.name.split(".")
    if not mod.is_package:
        parts = parts[:-1]
    drop = stmt.level - 1
    if drop:
        parts = parts[: len(parts) - drop] if drop < len(parts) else []
    base = ".".join(parts)
    if stmt.module:
        base = f"{base}.{stmt.module}" if base else stmt.module
    return base


def _string_list(node: ast.expr) -> list[str] | None:
    if isinstance(node, ast.List | ast.Tuple):
        out = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                out.append(elt.value)
            else:
                return None
        return out
    return None


def _collect_class(node: ast.ClassDef, mod: Module, prefix: str) -> None:
    qualname = f"{prefix}{node.name}"
    bases = tuple(ast.unparse(b) for b in node.bases)
    attr_events: list[TypeEvent] = []
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            attr_events.append(("ann", stmt.target.id, ast.unparse(stmt.annotation)))
    info = ClassInfo(module=mod.name, qualname=qualname, bases=bases, lineno=node.lineno)
    mod.classes.append(info)
    _walk_scope(node.body, mod, prefix=f"{qualname}.", cls=qualname)
    for func in node.body:
        if isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef) and func.name == "__init__":
            attr_events.extend(_self_attr_events(func))
    info.attr_events = tuple(attr_events)


def _self_attr_events(init: ast.FunctionDef | ast.AsyncFunctionDef) -> list[TypeEvent]:
    """Collect attribute types assigned in ``__init__``.

    Type evidence comes from annotations and constructor calls assigned to
    ``self`` attributes.
    """
    events: list[TypeEvent] = []
    for stmt in ast.walk(init):
        match stmt:
            case ast.AnnAssign(
                target=ast.Attribute(value=ast.Name(id="self"), attr=attr), annotation=ann
            ):
                events.append(("ann", attr, ast.unparse(ann)))
            case ast.Assign(
                targets=[ast.Attribute(value=ast.Name(id="self"), attr=attr)],
                value=ast.Call() as call,
            ):
                parts, _ = _callee_parts(call.func)
                events.append(("call", attr, parts))
            case _:
                pass
    return events


def _collect_func(
    node: ast.FunctionDef | ast.AsyncFunctionDef, mod: Module, prefix: str, cls: str | None
) -> None:
    qualname = f"{prefix}{node.name}"
    steps: list[RawStep] = []
    _emit_body(node.body, steps, mod, qualname)
    fd = FuncDef(
        module=mod.name,
        qualname=qualname,
        name=node.name,
        cls=cls,
        signature=format_signature(node),
        steps=tuple(steps),
        type_events=tuple(_local_type_events(node)),
        lineno=node.lineno,
    )
    mod.funcs.append(fd)


def _local_type_events(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[TypeEvent]:
    """Collect ordered name-to-type evidence from parameters and assignments."""
    events: list[TypeEvent] = []
    a = node.args
    for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs):
        if arg.annotation is not None:
            events.append(("ann", arg.arg, ast.unparse(arg.annotation)))
    for stmt in ast.walk(node):
        match stmt:
            case ast.AnnAssign(target=ast.Name(id=name), annotation=ann):
                events.append(("ann", name, ast.unparse(ann)))
            case ast.Assign(targets=[ast.Name(id=name)], value=ast.Call() as call):
                parts, _ = _callee_parts(call.func)
                events.append(("call", name, parts))
            case _:
                pass
    return events


def _emit_body(body: list[ast.stmt], steps: list[RawStep], mod: Module, qual: str) -> None:
    for stmt in body:
        _emit_stmt(stmt, steps, mod, qual)


def _sub_steps(body: list[ast.stmt], mod: Module, qual: str) -> tuple[RawStep, ...]:
    out: list[RawStep] = []
    _emit_body(body, out, mod, qual)
    return tuple(out)


def _emit_stmt(stmt: ast.stmt, steps: list[RawStep], mod: Module, qual: str) -> None:
    match stmt:
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            # Index a nested definition as "outer.inner" without adding a step.
            _collect_func(stmt, mod, f"{qual}.", None)
        case ast.ClassDef():
            pass
        case ast.If():
            _emit_if(stmt, steps, mod, qual)
        case ast.For() | ast.AsyncFor():
            _emit_expr(stmt.iter, steps)
            label = f"for {ast.unparse(stmt.target)} in {ast.unparse(stmt.iter)}"
            steps.append(RawBranch("for", label, _sub_steps(stmt.body, mod, qual)))
            if stmt.orelse:
                steps.append(RawBranch("else", "else", _sub_steps(stmt.orelse, mod, qual)))
        case ast.While():
            _emit_expr(stmt.test, steps)
            label = f"while {ast.unparse(stmt.test)}"
            steps.append(RawBranch("while", label, _sub_steps(stmt.body, mod, qual)))
            if stmt.orelse:
                steps.append(RawBranch("else", "else", _sub_steps(stmt.orelse, mod, qual)))
        case ast.Try() | ast.TryStar():
            star = "*" if isinstance(stmt, ast.TryStar) else ""
            steps.append(RawBranch("try", "try", _sub_steps(stmt.body, mod, qual)))
            for handler in stmt.handlers:
                label = f"except{star}"
                if handler.type is not None:
                    label += f" {ast.unparse(handler.type)}"
                steps.append(RawBranch("except", label, _sub_steps(handler.body, mod, qual)))
            if stmt.orelse:
                steps.append(RawBranch("else", "else", _sub_steps(stmt.orelse, mod, qual)))
            if stmt.finalbody:
                steps.append(RawBranch("finally", "finally", _sub_steps(stmt.finalbody, mod, qual)))
        case ast.Match():
            _emit_expr(stmt.subject, steps)
            arms = []
            for case_ in stmt.cases:
                label = f"case {ast.unparse(case_.pattern)}"
                if case_.guard is not None:
                    label += f" if {ast.unparse(case_.guard)}"
                arms.append(RawBranch("case", label, _sub_steps(case_.body, mod, qual)))
            steps.append(RawBranch("match", f"match {ast.unparse(stmt.subject)}", tuple(arms)))
        case ast.With() | ast.AsyncWith():
            # Treat a `with` block as transparent and record its context-manager calls.
            for item in stmt.items:
                _emit_expr(item.context_expr, steps)
            _emit_body(stmt.body, steps, mod, qual)
        case _:
            for child in ast.iter_child_nodes(stmt):
                if isinstance(child, ast.expr):
                    _emit_expr(child, steps)


def _emit_if(stmt: ast.If, steps: list[RawStep], mod: Module, qual: str) -> None:
    # The first condition is always evaluated. Each elif condition is evaluated
    # only when control reaches that branch.
    _emit_expr(stmt.test, steps)
    label = f"if {ast.unparse(stmt.test)}"
    steps.append(RawBranch("if", label, _sub_steps(stmt.body, mod, qual)))
    node = stmt
    while node.orelse:
        if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
            node = node.orelse[0]
            arm: list[RawStep] = []
            _emit_expr(node.test, arm)
            _emit_body(node.body, arm, mod, qual)
            steps.append(RawBranch("elif", f"elif {ast.unparse(node.test)}", tuple(arm)))
        else:
            steps.append(RawBranch("else", "else", _sub_steps(node.orelse, mod, qual)))
            break


def _emit_expr(node: ast.expr | ast.AST, steps: list[RawStep]) -> None:
    """Record calls in expression evaluation order.

    Calls in arguments are recorded before the enclosing call.
    """
    match node:
        case ast.Call():
            _emit_expr(node.func, steps)
            for arg in node.args:
                _emit_expr(arg, steps)
            for kw in node.keywords:
                _emit_expr(kw.value, steps)
            parts, known = _callee_parts(node.func)
            if known and len(parts) == 1 and parts[0] in _BUILTINS:
                return  # Omit built-in calls.
            steps.append(RawCall(parts=parts, text=ast.unparse(node.func)))
        case ast.Lambda():
            _emit_expr(node.body, steps)
        case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
            pass
        case _:
            for child in ast.iter_child_nodes(node):
                _emit_expr(child, steps)


def _callee_parts(func: ast.expr) -> tuple[tuple[str, ...], bool]:
    """Return dotted callee components and whether the receiver is a name.

    The first component is empty when the receiver cannot be represented as a
    plain name.
    """
    attrs: list[str] = []
    node = func
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    attrs.reverse()
    if isinstance(node, ast.Name):
        return (node.id, *attrs), True
    return ("", *attrs), False
