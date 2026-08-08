from __future__ import annotations

from defdiff.compare import build_call_tree, diff_entry, match_defs
from defdiff.render import Renderer, RenderOptions, render_stat

from .conftest import index_from


def render(before_files, after_files, entry, **opts):
    b, a = index_from(before_files), index_from(after_files)
    cs = match_defs(b, a)
    fulls = a.resolve_entry(entry) or b.resolve_entry(entry)
    full = fulls[0]
    match = cs.by_canon.get(full) or next(m for m in cs.matches if m.before == full)
    tb = build_call_tree(match.before, b) if match.before else None
    ta = build_call_tree(match.after, a) if match.after else None
    diff = diff_entry(tb, ta)
    if diff is None:
        return ""
    options = RenderOptions(color=False, **opts)
    return Renderer(options).render_entry(match, diff, a, b)


BEFORE = {
    "m.py": (
        "def entry():\n"
        "    setup()\n"
        "    work()\n"
        "def setup(): ...\n"
        "def work():\n"
        "    step_a()\n"
        "def step_a(): ...\n"
    )
}
AFTER = {
    "m.py": (
        "def entry():\n"
        "    setup()\n"
        "    work()\n"
        "def setup(): ...\n"
        "def work():\n"
        "    step_a()\n"
        "    step_b()\n"
        "def step_a(): ...\n"
        "def step_b(): ...\n"
    )
}


def test_basic_render_shape():
    out = render(BEFORE, AFTER, "entry")
    lines = out.splitlines()
    assert lines[0].startswith("entry — m.py")
    assert any(line.startswith("+") and "step_b" in line for line in lines)
    # unchanged setup() still visible as context
    assert any("setup()" in line for line in lines)


def test_signature_block_on_change():
    before = {"m.py": "def entry():\n    b()\ndef b(x): ...\n"}
    after = {"m.py": "def entry():\n    b()\ndef b(x, y): ...\n"}
    out = render(before, after, "entry")
    assert "- " in out and "def b(x)" in out
    assert "def b(x, y)" in out


def test_added_root_renders_fully():
    out = render({}, {"m.py": "def fresh():\n    inner()\ndef inner(): ...\n"}, "fresh")
    lines = out.splitlines()
    assert lines[0].startswith("+ fresh")
    assert any("inner()" in line and line.startswith("+") for line in lines)


def test_removed_root():
    out = render({"m.py": "def gone(): ...\n"}, {}, "gone")
    assert out.splitlines()[0].startswith("- gone")


def test_context_elision():
    calls_before = "".join(f"    c{i}()\n" for i in range(12))
    defs = "".join(f"def c{i}(): ...\n" for i in range(12))
    before = {"m.py": f"def entry():\n{calls_before}{defs}def new(): ...\n"}
    after = {"m.py": f"def entry():\n{calls_before}    new()\n{defs}def new(): ...\n"}
    out = render(before, after, "entry", context=2)
    assert "⋯ 10 more" in out
    assert "c0()" not in out  # far from the change, collapsed
    assert "c11()" in out  # inside the context window
    full = render(before, after, "entry", full=True)
    assert "c0()" in full


def test_dedup_repeated_changed_subtree():
    before = {
        "m.py": (
            "def entry():\n    a()\n    b()\n"
            "def a():\n    shared()\n"
            "def b():\n    shared()\n"
            "def shared():\n    pass\n"
        )
    }
    after = {
        "m.py": (
            "def entry():\n    a()\n    b()\n"
            "def a():\n    shared()\n"
            "def b():\n    shared()\n"
            "def shared():\n    extra()\n"
            "def extra(): ...\n"
        )
    }
    out = render(before, after, "entry")
    assert out.count("extra()") == 1
    assert "⤴" in out


def test_moved_annotation():
    before = {
        "pkg/old.py": "def worker():\n    pass\n",
        "pkg/main.py": "from pkg.old import worker\ndef run():\n    worker()\n",
    }
    after = {
        "pkg/new.py": "def worker():\n    pass\n",
        "pkg/main.py": "from pkg.new import worker\ndef run():\n    worker()\n",
    }
    out = render(before, after, "run")
    assert "(was pkg/old.py)" in out


def test_stat_output():
    b = index_from(
        {
            "m.py": "def gone(): ...\ndef stays(x): ...\n",
            "pkg/a.py": "def mover():\n    pass\n",
        }
    )
    a = index_from(
        {
            "m.py": "def stays(x, y): ...\ndef fresh(): ...\n",
            "pkg/b.py": "def mover():\n    pass\n",
        }
    )
    cs = match_defs(b, a)
    out = render_stat(cs, b, a, color=False)
    assert "+ m.fresh" in out
    assert "- m.gone" in out
    assert "→ pkg.a.mover → pkg.b.mover" in out
    assert "~ m.stays (signature)" in out
