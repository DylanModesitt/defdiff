from __future__ import annotations

import ast

from defdiff.extract import extract_module, format_signature, module_name_for_path
from defdiff.model import RawBranch, RawCall


def steps_of(source: str, qualname: str = "f"):
    mod = extract_module("m", "m.py", source)
    fd = next(f for f in mod.funcs if f.qualname == qualname)
    return fd.steps


def test_module_name_for_path():
    assert module_name_for_path("pkg/sub/mod.py") == ("pkg.sub.mod", False)
    assert module_name_for_path("pkg/__init__.py") == ("pkg", True)
    assert module_name_for_path("src/pkg/mod.py") == ("pkg.mod", False)


def test_calls_in_eval_order():
    steps = steps_of("def f():\n    outer(inner())\n")
    assert [s.parts for s in steps if isinstance(s, RawCall)] == [("inner",), ("outer",)]


def test_builtins_dropped():
    steps = steps_of("def f(xs):\n    return len(sorted(xs))\n")
    assert steps == ()


def test_attribute_chain_parts():
    (call,) = steps_of("def f(self):\n    self.writer.write()\n", qualname="f")
    assert isinstance(call, RawCall)
    assert call.parts == ("self", "writer", "write")
    assert call.text == "self.writer.write"


def test_unknown_receiver():
    (call,) = steps_of("def f(x):\n    x[0].solve()\n")
    assert isinstance(call, RawCall)
    assert call.parts == ("", "solve")


def test_if_elif_else_flattening():
    src = """
def f(x):
    if x:
        a()
    elif y:
        b()
    else:
        c()
"""
    steps = steps_of(src)
    kinds = [s.kind for s in steps if isinstance(s, RawBranch)]
    assert kinds == ["if", "elif", "else"]
    elif_arm = steps[1]
    assert isinstance(elif_arm, RawBranch)
    assert elif_arm.label == "elif y"


def test_test_expr_calls_precede_branch():
    steps = steps_of("def f(x):\n    if check(x):\n        act()\n")
    assert isinstance(steps[0], RawCall) and steps[0].parts == ("check",)
    assert isinstance(steps[1], RawBranch) and steps[1].kind == "if"


def test_try_except_finally():
    src = """
def f():
    try:
        risky()
    except ValueError as e:
        handle(e)
    finally:
        cleanup()
"""
    steps = steps_of(src)
    kinds = [s.kind for s in steps if isinstance(s, RawBranch)]
    assert kinds == ["try", "except", "finally"]
    assert steps[1].label == "except ValueError"


def test_match_case():
    src = """
def f(cmd):
    match cmd:
        case "go":
            go()
        case _:
            stop()
"""
    (match_step,) = steps_of(src)
    assert isinstance(match_step, RawBranch) and match_step.kind == "match"
    assert [c.label for c in match_step.children] == ["case 'go'", "case _"]


def test_with_transparent():
    src = """
def f():
    with open_ctx() as c:
        work(c)
"""
    steps = steps_of(src)
    assert [s.parts for s in steps if isinstance(s, RawCall)] == [("open_ctx",), ("work",)]


def test_nested_def_indexed_not_stepped():
    src = """
def f():
    def helper():
        deep()
    helper()
"""
    mod = extract_module("m", "m.py", src)
    quals = {f.qualname for f in mod.funcs}
    assert quals == {"f", "f.helper"}
    steps = next(f for f in mod.funcs if f.qualname == "f").steps
    assert [s.parts for s in steps if isinstance(s, RawCall)] == [("helper",)]


def test_signature_formatting():
    src = "@decorate\nasync def f(a, b: int = 3, /, c=1, *args, d: str = 'x', **kw) -> None: ...\n"
    node = ast.parse(src).body[0]
    sig = format_signature(node)
    assert sig.text == ("async def f(a, b: int = 3, /, c=1, *args, d: str = 'x', **kw) -> None")
    assert sig.decorators == ("@decorate",)


def test_relative_import_resolution():
    mod = extract_module(
        "pkg.sub.mod", "pkg/sub/mod.py", "from ..core import thing\nfrom . import x\n"
    )
    assert mod.imports["thing"] == "pkg.core.thing"
    assert mod.imports["x"] == "pkg.sub.x"


def test_relative_import_from_package_init():
    mod = extract_module(
        "pkg.sub", "pkg/sub/__init__.py", "from .impl import solve\n", is_package=True
    )
    assert mod.imports["solve"] == "pkg.sub.impl.solve"


def test_dunder_all():
    mod = extract_module("m", "m.py", "__all__ = ['a', 'b']\n")
    assert mod.dunder_all == frozenset({"a", "b"})


def test_class_attr_events_from_annotations_and_init():
    src = """
class C:
    cache: Cache

    def __init__(self):
        self.writer = JsonWriter()
"""
    mod = extract_module("m", "m.py", src)
    (ci,) = mod.classes
    assert ("ann", "cache", "Cache") in ci.attr_events
    assert ("call", "writer", ("JsonWriter",)) in ci.attr_events
