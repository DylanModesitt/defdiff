"""Compare resolved definitions and call trees.

Definitions are matched by full key first, then by a unique tail key. A
tail-key match records a move. Changes are detected from fingerprints that
contain the signature and ordered call and branch structure. Definition and
resolved-call keys in the fingerprints do not include module paths.

Affected public entry points are selected from the caller graph. Their call
trees are compared by aligning child match keys with LCS. After alignment,
removed and added siblings with the same method name or branch family are
paired as one change. This represents a changed binding or condition without
adding two complete subtrees to the result.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Literal

from .model import BranchStep, CallNode, CallStep, DiffNode, Func, Step
from .resolve import Index

type DefStatus = Literal["same", "added", "removed", "changed", "moved"]
type RootMode = Literal["top", "local", "all"]
type Pairing = tuple[CallNode | None, CallNode | None]

DEFAULT_DEPTH = 8


@dataclass(slots=True)
class DefMatch:
    """A definition matched between two snapshots."""

    before: str | None  # Full key in the before index.
    after: str | None  # Full key in the after index.
    moved: bool = False
    changed: bool = False  # The fingerprints differ.
    sig_changed: bool = False

    @property
    def canon(self) -> str:
        key = self.after or self.before
        assert key is not None
        return key

    @property
    def status(self) -> DefStatus:
        if self.before is None:
            return "added"
        if self.after is None:
            return "removed"
        if self.changed:
            return "changed"
        if self.moved:
            return "moved"
        return "same"


@dataclass(slots=True)
class ChangeSet:
    """Definition matches between two snapshots."""

    matches: list[DefMatch] = field(default_factory=list)
    by_canon: dict[str, DefMatch] = field(default_factory=dict)

    def interesting(self) -> list[DefMatch]:
        return [m for m in self.matches if m.status != "same"]


def match_defs(before: Index, after: Index) -> ChangeSet:
    """Match definitions between two snapshots."""
    cs = ChangeSet()
    before_left: dict[str, Func] = dict(before.funcs)
    after_left: dict[str, Func] = dict(after.funcs)

    for full in list(before_left):
        if full in after_left:
            cs.matches.append(_pair(before_left.pop(full), after_left.pop(full)))

    by_tail_b: dict[str, list[Func]] = defaultdict(list)
    by_tail_a: dict[str, list[Func]] = defaultdict(list)
    for f in before_left.values():
        by_tail_b[f.tail].append(f)
    for f in after_left.values():
        by_tail_a[f.tail].append(f)
    for tail, bs in by_tail_b.items():
        as_ = by_tail_a.get(tail, [])
        if len(bs) == 1 and len(as_) == 1:
            cs.matches.append(_pair(bs[0], as_[0], moved=True))
            del before_left[bs[0].full]
            del after_left[as_[0].full]

    cs.matches.extend(DefMatch(before=f.full, after=None) for f in before_left.values())
    cs.matches.extend(DefMatch(before=None, after=f.full) for f in after_left.values())

    for m in cs.matches:
        cs.by_canon[m.canon] = m
    return cs


def infer_entries(
    before: Index, after: Index, cs: ChangeSet, *, mode: RootMode = "top"
) -> list[DefMatch]:
    """Select public definitions for output.

    ``top`` selects affected public definitions that have no affected caller.
    ``local`` selects directly changed public definitions. ``all`` selects
    every affected public definition.
    """
    seeds = {m.canon for m in cs.matches if m.status in ("added", "removed", "changed")}
    if not seeds:
        return []

    callers = _canonical_callers(before, after, cs)

    affected = set(seeds)
    frontier = list(seeds)
    while frontier:
        node = frontier.pop()
        for caller in callers.get(node, ()):
            if caller not in affected:
                affected.add(caller)
                frontier.append(caller)

    public_affected: set[str] = set()
    for c in affected:
        m = cs.by_canon.get(c)
        if m is not None and _is_public(m, before, after):
            public_affected.add(c)

    if mode == "local":
        chosen = public_affected & seeds
    elif mode == "all":
        chosen = public_affected
    else:
        chosen = set()
        for c in public_affected:
            has_affected_caller = any(x in affected for x in callers.get(c, ()))
            if not has_affected_caller:
                chosen.add(c)

    def sort_key(c: str) -> tuple[bool, str, int]:
        m = cs.by_canon[c]
        f = (after.funcs.get(m.after) if m.after else None) or before.funcs.get(m.before)
        assert f is not None
        return (is_test_path(f.path), f.path, f.lineno)

    return [cs.by_canon[c] for c in sorted(chosen, key=sort_key)]


def resolve_explicit_entries(
    entries: list[str], before: Index, after: Index, cs: ChangeSet
) -> list[DefMatch]:
    """Resolve user-supplied entry names to matched definitions."""
    out: list[DefMatch] = []
    seen: set[str] = set()
    for entry in entries:
        fulls = after.resolve_entry(entry) or before.resolve_entry(entry)
        if not fulls:
            raise LookupError(f"entrypoint not found: {entry}")
        if len(fulls) > 1:
            listing = "\n  ".join(sorted(fulls))
            raise LookupError(f"ambiguous entrypoint {entry!r}; candidates:\n  {listing}")
        full = fulls[0]
        match = cs.by_canon.get(full)
        if match is None:
            match = next((m for m in cs.matches if m.before == full), None)
        if match is None:
            raise LookupError(f"entrypoint not found in either snapshot: {entry}")
        if match.canon not in seen:
            seen.add(match.canon)
            out.append(match)
    return out


def is_test_path(path: str) -> bool:
    parts = path.split("/")
    in_test_dir = any(p in ("tests", "test") for p in parts[:-1])
    return in_test_dir or parts[-1].startswith("test_")


def build_call_tree(full: str, index: Index, max_depth: int = DEFAULT_DEPTH) -> CallNode:
    """Build a call tree from the resolved targets of a definition."""
    func = index.funcs[full]
    root = CallNode(
        key=func.tail,
        label=func.tail,
        full=full,
        module=func.module,
        path=func.path,
        sig=func.signature,
    )
    root.children = _expand_steps(func.steps, index, 1, max_depth, {full})
    return root


def diff_trees(before: CallNode | None, after: CallNode | None) -> DiffNode:
    """Return the structural difference between two call trees."""
    node = _diff_node(before, after)
    if node is None:
        raise ValueError("diff_trees called with no trees")
    return node


def diff_entry(before_tree: CallNode | None, after_tree: CallNode | None) -> DiffNode | None:
    """Compare two entry-point trees, or return ``None`` if they are equal."""
    if before_tree is None and after_tree is None:
        return None
    node = diff_trees(before_tree, after_tree)
    if not tree_has_changes(node):
        return None
    return node


def tree_has_changes(node: DiffNode) -> bool:
    if node.status != "same" or node.moved_from or node.sig_changed:
        return True
    return any(tree_has_changes(c) for c in node.children)


def _pair(b: Func, a: Func, *, moved: bool = False) -> DefMatch:
    return DefMatch(
        before=b.full,
        after=a.full,
        moved=moved or b.module != a.module,
        changed=b.fingerprint != a.fingerprint,
        sig_changed=b.signature.normalized != a.signature.normalized,
    )


def _is_public(m: DefMatch, before: Index, after: Index) -> bool:
    fb = before.funcs.get(m.before) if m.before else None
    fa = after.funcs.get(m.after) if m.after else None
    return bool((fa and fa.public) or (fb and fb.public))


def _canonical_callers(before: Index, after: Index, cs: ChangeSet) -> dict[str, set[str]]:
    """Build a caller graph over canonical IDs from both snapshots."""
    canon_of_before = {m.before: m.canon for m in cs.matches if m.before}
    canon_of_after = {m.after: m.canon for m in cs.matches if m.after}

    callers: dict[str, set[str]] = defaultdict(set)
    for canon_of, index in ((canon_of_before, before), (canon_of_after, after)):
        for callee, edge_callers in _caller_edges(index).items():
            canon = canon_of.get(callee)
            if canon is None:
                continue
            for caller in edge_callers:
                caller_canon = canon_of.get(caller)
                if caller_canon is not None:
                    callers[canon].add(caller_canon)
    return callers


def _caller_edges(index: Index) -> dict[str, set[str]]:
    """Map each full callee key to the full keys of its callers."""
    edges: dict[str, set[str]] = defaultdict(set)

    def walk(steps: tuple[Step, ...], caller: str) -> None:
        for s in steps:
            if isinstance(s, BranchStep):
                walk(s.children, caller)
            elif s.target:
                edges[s.target].add(caller)

    for func in index.funcs.values():
        walk(func.steps, func.full)
    return edges


def _expand_steps(
    steps: tuple[Step, ...],
    index: Index,
    depth: int,
    max_depth: int,
    visiting: set[str],
) -> list[CallNode]:
    out: list[CallNode] = []
    for step in steps:
        if isinstance(step, BranchStep):
            node = CallNode(
                key=_branch_key(step.kind, step.label),
                label=step.label,
                kind="branch",
                children=_expand_steps(step.children, index, depth, max_depth, visiting),
            )
            out.append(node)
        else:
            out.append(_expand_call(step, index, depth, max_depth, visiting))
    return out


def _expand_call(
    step: CallStep,
    index: Index,
    depth: int,
    max_depth: int,
    visiting: set[str],
) -> CallNode:
    func = index.funcs.get(step.target) if step.target else None
    if func is None:
        return CallNode(key=step.key, label=step.label, inferred=step.inferred)

    node = CallNode(
        key=step.key,
        label=step.label,
        full=func.full,
        module=func.module,
        path=func.path,
        sig=func.signature,
        inferred=step.inferred,
    )
    if func.full in visiting:
        node.cycle = True
        return node
    if depth >= max_depth:
        node.truncated = bool(func.steps)
        return node

    visiting.add(func.full)
    node.children = _expand_steps(func.steps, index, depth + 1, max_depth, visiting)
    visiting.discard(func.full)
    return node


def _branch_key(kind: str, label: str) -> str:
    """Return the match key for a branch arm.

    For ``if`` and ``elif``, the condition determines the key. Changing
    between these branch kinds does not count as a condition change.
    """
    if kind in ("if", "elif"):
        _, _, cond = label.partition(" ")
        return f"branch:cond:{cond or label}"
    return f"branch:{kind}:{label}"


def _diff_node(before: CallNode | None, after: CallNode | None) -> DiffNode | None:
    if before is None and after is None:
        return None
    if before is None:
        assert after is not None
        return _mark_tree(after, "added")
    if after is None:
        return _mark_tree(before, "removed")

    status: Literal["same", "changed"] = "same"
    moved_from = None
    before_label = None
    if before.kind == "branch" or after.kind == "branch":
        # Equal keys imply equal conditions. A different key is possible only
        # after branch-family pairing, so it represents a condition change.
        if before.key != after.key:
            status = "changed"
            before_label = before.label
    else:
        if _sig_text(before) != _sig_text(after):
            status = "changed"
        if before.module and after.module and before.module != after.module:
            status = "changed"
            moved_from = before.path or before.module
        if before.key != after.key:
            status = "changed"
            before_label = before.label

    # If only one node resolves to a definition, the binding changed but no
    # subtree can be compared. Omit the resolved node's children instead of
    # reporting its complete subtree as added or removed.
    before_children, after_children = before.children, after.children
    truncated = after.truncated or before.truncated
    if status == "changed":
        before_blind = before.full is None and not before.children
        after_blind = after.full is None and not after.children
        if before_blind != after_blind and (before.children or after.children):
            before_children, after_children = [], []
            truncated = True

    return DiffNode(
        key=after.key,
        label=after.label,
        status=status,
        kind=after.kind,
        before_label=before_label,
        sig_before=before.sig,
        sig_after=after.sig,
        moved_from=moved_from,
        full=after.full,
        path=after.path,
        inferred=after.inferred,
        cycle=after.cycle or before.cycle,
        truncated=truncated,
        children=_diff_children(before_children, after_children),
    )


def _mark_tree(node: CallNode, status: Literal["added", "removed"]) -> DiffNode:
    return DiffNode(
        key=node.key,
        label=node.label,
        status=status,
        kind=node.kind,
        sig_before=node.sig if status == "removed" else None,
        sig_after=node.sig if status == "added" else None,
        full=node.full,
        path=node.path,
        inferred=node.inferred,
        cycle=node.cycle,
        truncated=node.truncated,
        children=[_mark_tree(c, status) for c in node.children],
    )


def _diff_children(before: list[CallNode], after: list[CallNode]) -> list[DiffNode]:
    ops = _repair_pairs(_lcs_align(before, after))
    out: list[DiffNode] = []
    for b, a in ops:
        node = _diff_node(b, a)
        if node is not None:
            out.append(node)
    return out


def _lcs_align(before: list[CallNode], after: list[CallNode]) -> list[Pairing]:
    n, m = len(before), len(after)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row, next_row = dp[i], dp[i + 1]
        for j in range(m - 1, -1, -1):
            if _match_key(before[i]) == _match_key(after[j]):
                row[j] = next_row[j + 1] + 1
            else:
                row[j] = max(next_row[j], row[j + 1])

    ops: list[Pairing] = []
    i = j = 0
    while i < n and j < m:
        if _match_key(before[i]) == _match_key(after[j]):
            ops.append((before[i], after[j]))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            ops.append((before[i], None))
            i += 1
        else:
            ops.append((None, after[j]))
            j += 1
    ops.extend((before[k], None) for k in range(i, n))
    ops.extend((None, after[k]) for k in range(j, m))
    return ops


def _repair_pairs(ops: list[Pairing]) -> list[Pairing]:
    """Pair removed and added siblings with the same pairing key."""
    removed = [i for i, (b, a) in enumerate(ops) if b is not None and a is None]
    added = [i for i, (b, a) in enumerate(ops) if b is None and a is not None]
    if not removed or not added:
        return ops

    used: set[int] = set()
    drop: set[int] = set()
    merged: dict[int, CallNode] = {}
    for ri in removed:
        b = ops[ri][0]
        assert b is not None
        tail = _pair_key(b)
        if tail is None:
            continue
        for ai in added:
            if ai in used:
                continue
            a = ops[ai][1]
            assert a is not None
            if _pair_key(a) == tail:
                used.add(ai)
                drop.add(ri)
                merged[ai] = b
                break

    out: list[Pairing] = []
    for i, (b, a) in enumerate(ops):
        if i in drop:
            continue
        if i in merged:
            out.append((merged[i], a))
        else:
            out.append((b, a))
    return out


def _pair_key(node: CallNode) -> str | None:
    """Return the key used to pair removed and added siblings."""
    if node.kind == "branch":
        family = node.key.split(":", 2)[1]
        # Do not pair else arms because they have no condition.
        return None if family == "else" else f"branch:{family}"
    tail = node.key.rsplit(".", 1)[-1]
    return tail or None


def _match_key(node: CallNode) -> tuple[str, str]:
    return (node.kind, node.key)


def _sig_text(node: CallNode) -> str:
    return node.sig.normalized if node.sig else ""
