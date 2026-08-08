from __future__ import annotations

import ast
import shutil
import subprocess

import pytest

from defdiff.extract import format_signature
from defdiff.render import _sig_lines

from .conftest import index_from

LONG_SRC = (
    "def tx_schedule_table(psys: PowerSystem, datetimes: Sequence[dt.datetime] | "
    "Sequence[tuple[dt.datetime, dt.datetime]], events: Sequence[TxEvent] | None = None, "
    "close: Entities | None = None, open_: Entities | None = None) -> np.ndarray: ..."
)


def sig_of(src: str):
    return format_signature(ast.parse(src).body[0])


def test_short_signature_stays_one_line():
    sig = sig_of("def f(a, b: int = 3) -> None: ...")
    assert _sig_lines(sig) == ["def f(a, b: int = 3) -> None"]


def test_long_signature_wraps_black_style():
    sig = sig_of(LONG_SRC)
    lines = _sig_lines(sig)
    assert lines[0] == "def tx_schedule_table("
    assert lines[1] == "    psys: PowerSystem,"
    assert all(line.endswith(",") for line in lines[1:-1])
    assert lines[-1] == ") -> np.ndarray"


def test_wrap_keeps_separators_on_own_lines():
    sig = sig_of(
        "def f(aaaaaaaaaaaaaaaaaaaaaa, bbbbbbbbbbbbbbbbbbbbbb, /, cccccccccccccccccccccc, "
        "*, dddddddddddddddddddddd=1) -> None: ..."
    )
    lines = _sig_lines(sig)
    assert "    /," in lines
    assert "    *," in lines


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not on PATH")
def test_wrap_matches_ruff_format():
    sig = sig_of(LONG_SRC)
    ours = "\n".join(_sig_lines(sig)) + ":\n    pass\n"
    result = subprocess.run(
        ["ruff", "format", "--stdin-filename", "sig.py", "-"],
        input=ours,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == ours  # our layout is a fixed point of ruff format


def test_param_level_signature_diff():
    args = ", ".join(f"arg_number_{i}: SomeLongAnnotation | None = None" for i in range(5))
    before = {"m.py": f"def entry():\n    b()\ndef b({args}): ...\n"}
    after_args = args.replace(
        "arg_number_3: SomeLongAnnotation | None = None",
        "arg_number_3: Sequence[SomeLongAnnotation] | None = None",
    )
    after = {"m.py": f"def entry():\n    b()\ndef b({after_args}): ...\n"}

    from defdiff.compare import build_call_tree, diff_entry, match_defs
    from defdiff.render import Renderer, RenderOptions

    b, a = index_from(before), index_from(after)
    cs = match_defs(b, a)
    match = cs.by_canon["m.entry"]
    diff = diff_entry(build_call_tree("m.entry", b), build_call_tree("m.entry", a))
    out = Renderer(RenderOptions(color=False)).render_entry(match, diff, a, b)
    lines = out.splitlines()
    minus = [line for line in lines if line.startswith("-")]
    plus = [line for line in lines if line.startswith("+")]
    # only the edited parameter is flagged; the rest render as context
    assert len(minus) == 1 and "arg_number_3: SomeLongAnnotation" in minus[0]
    assert len(plus) == 1 and "arg_number_3: Sequence[SomeLongAnnotation]" in plus[0]
    assert any(line.startswith("  ") and "arg_number_0" in line for line in lines)
