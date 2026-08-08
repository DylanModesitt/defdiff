from __future__ import annotations

from defdiff.compare import build_call_tree, diff_entry, diff_trees, infer_entries, match_defs

from .conftest import index_from


def entry_diff(before_files, after_files, entry, depth=8):
    b, a = index_from(before_files), index_from(after_files)
    tb = build_call_tree(b.resolve_entry(entry)[0], b, depth) if b.resolve_entry(entry) else None
    ta = build_call_tree(a.resolve_entry(entry)[0], a, depth) if a.resolve_entry(entry) else None
    return diff_entry(tb, ta)


def by_key(nodes, key):
    return next(n for n in nodes if n.key == key)


def test_no_change_returns_none():
    files = {"m.py": "def a():\n    b()\ndef b(): ...\n"}
    assert entry_diff(files, files, "a") is None


def test_added_and_removed_calls():
    before = {"m.py": "def a():\n    x()\n    y()\ndef x(): ...\ndef y(): ...\ndef z(): ...\n"}
    after = {"m.py": "def a():\n    x()\n    z()\ndef x(): ...\ndef y(): ...\ndef z(): ...\n"}
    diff = entry_diff(before, after, "a")
    assert [c.status for c in diff.children] == ["same", "removed", "added"]
    assert by_key(diff.children, "y").status == "removed"
    assert by_key(diff.children, "z").status == "added"


def test_relocation_matches_as_changed_not_add_remove():
    before = {
        "pkg/old.py": "def worker():\n    pass\n",
        "pkg/main.py": "from pkg.old import worker\ndef run():\n    worker()\n",
    }
    after = {
        "pkg/new.py": "def worker():\n    pass\n",
        "pkg/main.py": "from pkg.new import worker\ndef run():\n    worker()\n",
    }
    diff = entry_diff(before, after, "run")
    (worker,) = diff.children
    assert worker.status == "changed"
    assert worker.moved_from == "pkg/old.py"


def test_signature_change_marks_node_changed():
    before = {"m.py": "def a():\n    b()\ndef b(x): ...\n"}
    after = {"m.py": "def a():\n    b()\ndef b(x, *, flag=False): ...\n"}
    diff = entry_diff(before, after, "a")
    (b_node,) = diff.children
    assert b_node.status == "changed"
    assert b_node.sig_changed
    assert "flag" in b_node.sig_after.text


def test_branch_condition_edit_is_changed_with_before_label():
    before = {"m.py": "def a(x):\n    if x > 1:\n        go()\ndef go(): ...\n"}
    after = {"m.py": "def a(x):\n    if x > 2:\n        go()\ndef go(): ...\n"}
    diff = entry_diff(before, after, "a")
    branch = by_key(diff.children, "branch:cond:x > 2")
    assert branch.status == "changed"
    assert branch.before_label == "if x > 1"
    assert branch.label == "if x > 2"
    assert [c.status for c in branch.children] == ["same"]


def test_if_to_elif_promotion_is_silent_and_insert_does_not_cascade():
    before = {
        "m.py": (
            "def a(x):\n"
            "    if x == 1:\n        one()\n"
            "    elif x == 2:\n        two()\n"
            "def one(): ...\ndef two(): ...\ndef pre(): ...\n"
        )
    }
    after = {
        "m.py": (
            "def a(x):\n"
            "    if x == 0:\n        pre()\n"
            "    elif x == 1:\n        one()\n"
            "    elif x == 2:\n        two()\n"
            "def one(): ...\ndef two(): ...\ndef pre(): ...\n"
        )
    }
    diff = entry_diff(before, after, "a")
    statuses = {c.label: c.status for c in diff.children}
    # The new arm is added. Existing arms still match after if-to-elif promotion.
    assert statuses["if x == 0"] == "added"
    assert statuses["elif x == 1"] == "same"
    assert statuses["elif x == 2"] == "same"


def test_repair_pairs_resolution_shift():
    # The receiver is unresolved before the annotation and resolved after it.
    before = {
        "s.py": (
            "class JsonWriter:\n    def write(self): ...\n"
            "class TextWriter:\n    def write(self): ...\n"
        ),
        "m.py": "def run(x):\n    x.write()\n",
    }
    after = {
        "s.py": (
            "class JsonWriter:\n    def write(self): ...\n"
            "class TextWriter:\n    def write(self): ...\n"
        ),
        "m.py": "from s import JsonWriter\ndef run(x: JsonWriter):\n    x.write()\n",
    }
    diff = entry_diff(before, after, "run")
    (node,) = diff.children
    assert node.status == "changed"
    assert node.before_label == "x.write"
    assert node.key == "JsonWriter.write"


def test_cycle_marker():
    files = {"m.py": "def a():\n    b()\ndef b():\n    a()\n    c()\ndef c(): ...\n"}
    changed = {"m.py": "def a():\n    b()\ndef b():\n    a()\ndef c(): ...\n"}
    diff = entry_diff(files, changed, "a")
    b_node = by_key(diff.children, "b")
    a_back = by_key(b_node.children, "a")
    assert a_back.cycle


def test_infer_entries_top_mode():
    before = {
        "pkg/api.py": ("from pkg.core import solve\ndef run():\n    solve()\n"),
        "pkg/core.py": "def solve():\n    _helper()\ndef _helper(): ...\n",
    }
    after = {
        "pkg/api.py": ("from pkg.core import solve\ndef run():\n    solve()\n"),
        "pkg/core.py": (
            "def solve():\n    _helper()\ndef _helper():\n    extra()\ndef extra(): ...\n"
        ),
    }
    b, a = index_from(before), index_from(after)
    cs = match_defs(b, a)
    tops = infer_entries(b, a, cs, mode="top")
    assert [m.canon for m in tops] == ["pkg.api.run"]
    locals_ = infer_entries(b, a, cs, mode="local")
    # _helper changed directly but is private; extra is a new public def
    assert [m.canon for m in locals_] == ["pkg.core.extra"]


def test_match_defs_move_detection():
    before = index_from({"pkg/a.py": "def fn():\n    pass\n"})
    after = index_from({"pkg/b.py": "def fn():\n    pass\n"})
    cs = match_defs(before, after)
    (m,) = cs.matches
    assert m.status == "moved"
    assert m.before == "pkg.a.fn"
    assert m.after == "pkg.b.fn"


def test_moved_and_changed_counts_as_changed():
    before = index_from({"pkg/a.py": "def fn():\n    pass\n"})
    after = index_from({"pkg/b.py": "def fn(x):\n    pass\n"})
    cs = match_defs(before, after)
    (m,) = cs.matches
    assert m.status == "changed"
    assert m.moved and m.sig_changed


def test_diff_trees_root_pairing():
    b = index_from({"m.py": "def a():\n    x()\ndef x(): ...\n"})
    a = index_from({"m.py": "def a():\n    x()\ndef x(): ...\n"})
    tb = build_call_tree("m.a", b)
    ta = build_call_tree("m.a", a)
    root = diff_trees(tb, ta)
    assert root.status == "same"
