"""Render call-tree comparisons as text.

Each line has a Git-style status gutter containing ``+``, ``-``, or ``~``.
Tree connectors appear to the right of the gutter. By default, unchanged
subtrees are replaced by an ellipsis and long runs of unchanged siblings are
replaced by a count. ``--context`` sets the number of siblings retained around
each change.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Literal

from .compare import ChangeSet, DefMatch
from .model import DiffNode, DiffStatus, Signature
from .resolve import Index

type SigMode = Literal["none", "entry", "changed", "all"]

_MAX_LABEL = 88
_WRAP_WIDTH = 88


@dataclass(slots=True)
class RenderOptions:
    color: bool = True
    sig_mode: SigMode = "changed"
    context: int = 2
    full: bool = False  # Disable pruning, elision, and deduplication.
    # Stop inlining added and removed subtrees at this relative depth. Render
    # definitions at the limit as separate entries.
    added_depth: int = 4


class Renderer:
    """Track rendering state across entries.

    Each change is expanded once by default. Later references do not cause its
    ancestor chain to be included again. Entries with no unreported changes
    are omitted. ``--full`` disables this behavior.
    """

    def __init__(self, options: RenderOptions) -> None:
        self.o = options
        self.p = _Palette(options.color)
        self._changes: dict[int, bool] = {}
        self._expanded: set[tuple[str | None, str]] = set()
        self._sighted: set[tuple[str, str]] = set()
        self._always = False
        self.rendered_fulls: set[str] = set()

    def render_entry(
        self,
        match: DefMatch,
        diff: DiffNode,
        index_after: Index,
        index_before: Index,
        *,
        always: bool = False,
    ) -> str | None:
        """Render one entry, or return ``None`` if it has no unreported changes."""
        if not always and not self._novel(diff):
            return None
        self._always = always
        if diff.full is not None and diff.status != "same":
            self._sighted.add((diff.full, diff.status))
            self.rendered_fulls.add(diff.full)

        func = None
        if match.after is not None:
            func = index_after.funcs.get(match.after)
        if func is None and match.before is not None:
            func = index_before.funcs.get(match.before)

        loc = f" — {func.path}" if func else ""
        if diff.moved_from:
            loc += f" (was {diff.moved_from})"
        status_mark = ""
        if diff.status == "added":
            status_mark = self.p.add("+ ")
        elif diff.status == "removed":
            status_mark = self.p.rem("- ")

        lines = [f"{status_mark}{self.p.head(diff.label)}{self.p.dim(loc)}"]
        if self.o.sig_mode != "none":
            lines.extend(self._sig_block(diff, indent="  ", gutterless=True))

        force = diff.status in ("added", "removed")
        children = self._plan_children(diff, force)
        for i, item in enumerate(children):
            self._walk(item, lines, "", i == len(children) - 1, force, fdepth=1)
        return "\n".join(lines)

    def uncovered(self) -> list[str]:
        """Return referenced added or removed definitions not yet shown."""
        return [
            full
            for full, status in self._sighted
            if status in ("added", "removed") and full not in self.rendered_fulls
        ]

    def _plan_children(self, node: DiffNode, force: bool) -> list[DiffNode | int]:
        """Select the children to render.

        Replace runs without unreported changes with a count. Retain the
        configured number of siblings around each unreported change.
        """
        kids = node.children
        if self.o.full or force or not kids:
            return list(kids)
        flags = [self._novel(c) for c in kids]
        if not any(flags):
            return []
        keep = [False] * len(kids)
        for i, flag in enumerate(flags):
            if flag:
                lo = max(0, i - self.o.context)
                hi = min(len(kids), i + self.o.context + 1)
                for k in range(lo, hi):
                    keep[k] = True
        out: list[DiffNode | int] = []
        run = 0
        for i, kid in enumerate(kids):
            if keep[i]:
                if run:
                    out.append(run)
                    run = 0
                out.append(kid)
            else:
                run += 1
        if run:
            out.append(run)
        return out

    def _walk(
        self,
        item: DiffNode | int,
        lines: list[str],
        indent: str,
        is_last: bool,
        force: bool,
        fdepth: int = 0,
    ) -> None:
        glyph = "└─ " if is_last else "├─ "
        if isinstance(item, int):
            lines.append(f"  {indent}{glyph}{self.p.dim(f'⋯ {item} more')}")
            return

        node = item
        if node.full and node.status != "same":
            self._sighted.add((node.full, node.status))

        gutter = self._paint(node.status, _STATUS_GUTTER[node.status])
        label = self._paint_label(node, self._label(node))
        line = f"{gutter} {indent}{glyph}{label}"

        force_here = force or node.status in ("added", "removed")
        expandable = bool(node.children)
        expand = expandable and (
            self.o.full or force_here or any(self._novel(c) for c in node.children)
        )

        capped = expand and self._cap_inlining(node, force_here, fdepth)
        if capped:
            expand = False

        deduped = False
        if expand and node.full is not None and not self.o.full:
            dedup_key = (node.full, node.status)
            if dedup_key in self._expanded:
                expand = False
                deduped = True
            else:
                self._expanded.add(dedup_key)

        # A changed definition is complete after its status line and signature
        # are shown. An added or removed definition is complete only after its
        # subtree is expanded.
        if node.full and node.status != "same":
            covered = node.status == "changed" or expand or deduped or not expandable
            if covered:
                self.rendered_fulls.add(node.full)

        suffix = self._suffix(node, expand, expandable, deduped, capped)
        if suffix:
            line += self.p.dim(suffix)
        lines.append(line)

        # Branch arms are alternate paths and do not get a continuation rail.
        rail = "   " if node.kind == "branch" or is_last else "│  "
        child_indent = f"{indent}{rail}"

        show_sig_change = node.sig_changed and node.status != "same"
        if self.o.sig_mode in ("changed", "all") and show_sig_change:
            lines.extend(self._sig_block(node, indent=f"  {child_indent}", gutterless=False))
        elif self.o.sig_mode == "all" and node.sig_after and expand:
            for text in _sig_lines(node.sig_after):
                lines.append(f"  {child_indent}{self.p.dim(text)}")

        if not expand:
            return
        planned = self._plan_children(node, force_here)
        next_fdepth = fdepth + 1 if force_here else 0
        for i, child in enumerate(planned):
            self._walk(child, lines, child_indent, i == len(planned) - 1, force_here, next_fdepth)

    def _cap_inlining(self, node: DiffNode, force_here: bool, fdepth: int) -> bool:
        """Report whether to stop inlining an added or removed definition.

        A definition at the limit is queued immediately after the current
        entry so that related definitions remain adjacent.
        """
        if not force_here or self.o.full or self._always:
            return False
        return node.full is not None and fdepth >= self.o.added_depth

    def _suffix(
        self, node: DiffNode, expand: bool, expandable: bool, deduped: bool, capped: bool
    ) -> str:
        if node.cycle:
            return " ⇄"
        if deduped:
            return " ⤴"
        if capped:
            return " ▸"
        if expandable and not expand:
            # Use the reference marker for changes shown elsewhere and an
            # ellipsis for an unchanged subtree.
            below_changed = any(self._has_changes(c) for c in node.children)
            return " ⤴" if below_changed else " …"
        if node.truncated:
            return " …"
        return ""

    def _has_changes(self, node: DiffNode) -> bool:
        key = id(node)
        cached = self._changes.get(key)
        if cached is not None:
            return cached
        result = node.status != "same" or any(self._has_changes(c) for c in node.children)
        self._changes[key] = result
        return result

    def _novel(self, node: DiffNode) -> bool:
        """Report whether a subtree contains an unreported change."""
        if self.o.full:
            return self._has_changes(node)
        if node.status != "same" and (
            node.full is None or (node.full, node.status) not in self._sighted
        ):
            return True
        return any(self._novel(c) for c in node.children)

    def _label(self, node: DiffNode) -> str:
        label = node.label
        if node.kind == "call" and not label.endswith(")"):
            label += "()"
        if node.status == "changed" and node.before_label and node.before_label != node.label:
            before = node.before_label
            if node.kind == "call" and not before.endswith(")"):
                before += "()"
            label = f"{before} → {label}"
        if node.kind == "branch" and len(label) > _MAX_LABEL:
            label = label[: _MAX_LABEL - 1] + "…"
        if node.moved_from:
            label += f"  (was {node.moved_from})"
        if node.inferred:
            label += " ≈"
        return label

    def _paint(self, status: DiffStatus, text: str) -> str:
        match status:
            case "added":
                return self.p.add(text)
            case "removed":
                return self.p.rem(text)
            case "changed":
                return self.p.chg(text)
            case _:
                return text

    def _paint_label(self, node: DiffNode, label: str) -> str:
        if node.status == "same" and node.kind == "branch":
            return self.p.branch(label)
        return self._paint(node.status, label)

    def _sig_block(self, node: DiffNode, indent: str, gutterless: bool) -> list[str]:
        """Format the signature for a tree node.

        Changed signatures use a line diff. Long signatures use Black-style
        wrapping so that a changed parameter affects only its line. Unchanged
        signatures are dimmed as context.
        """
        out: list[str] = []
        before, after = node.sig_before, node.sig_after
        width = max(48, _WRAP_WIDTH - len(indent))
        if node.sig_changed:
            assert before is not None and after is not None
            lines_b = _sig_lines(before, width)
            lines_a = _sig_lines(after, width)
            sm = difflib.SequenceMatcher(None, lines_b, lines_a, autojunk=False)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag == "equal":
                    for text in lines_a[j1:j2]:
                        out.append(f"  {indent}{self.p.dim(text)}")
                    continue
                if tag in ("replace", "delete"):
                    for text in lines_b[i1:i2]:
                        out.append(f"{self.p.rem('-')} {indent}{self.p.rem(text)}")
                if tag in ("replace", "insert"):
                    for text in lines_a[j1:j2]:
                        out.append(f"{self.p.add('+')} {indent}{self.p.add(text)}")
        elif node.status == "added" and after is not None:
            for text in _sig_lines(after, width):
                out.append(f"{self.p.add('+')} {indent}{self.p.add(text)}")
        elif node.status == "removed" and before is not None:
            for text in _sig_lines(before, width):
                out.append(f"{self.p.rem('-')} {indent}{self.p.rem(text)}")
        else:
            sig = after or before
            if sig is not None:
                prefix = "" if gutterless else "  "
                for text in _sig_lines(sig, width):
                    out.append(f"{prefix}{indent}{self.p.dim(text)}")
        return out


def render_stat(cs: ChangeSet, before: Index, after: Index, *, color: bool = True) -> str:
    """Render a definition-level summary."""
    p = _Palette(color)
    interesting = cs.interesting()
    if not interesting:
        return "no definition changes"

    counts = {"added": 0, "removed": 0, "moved": 0, "changed": 0}
    sig_count = 0
    for m in interesting:
        counts[m.status] += 1
        if m.sig_changed:
            sig_count += 1

    def func_of(m: DefMatch):
        f = after.funcs.get(m.after) if m.after else None
        return f or (before.funcs.get(m.before) if m.before else None)

    header_parts = [
        f"{len(interesting)} definitions changed:",
        p.add(f"+{counts['added']}"),
        p.rem(f"-{counts['removed']}"),
        p.chg(f"~{counts['changed']}"),
        p.dim(f"→{counts['moved']} moved"),
        p.dim(f"({sig_count} signature)"),
    ]
    lines = [" ".join(header_parts), ""]

    for m in sorted(interesting, key=lambda m: (func_of(m).path, func_of(m).lineno)):
        f = func_of(m)
        assert f is not None
        match m.status:
            case "added":
                lines.append(f"{p.add('+')} {f.full}")
            case "removed":
                lines.append(f"{p.rem('-')} {f.full}")
            case "moved":
                b = before.funcs[m.before]
                lines.append(f"{p.dim('→')} {b.full} → {f.full}")
            case "changed":
                note = _change_note(m, before, after)
                moved = p.dim(" (moved)") if m.moved else ""
                lines.append(f"{p.chg('~')} {f.full} {p.dim(f'({note})')}{moved}")
    return "\n".join(lines)


def _change_note(m: DefMatch, before: Index, after: Index) -> str:
    if not m.sig_changed:
        return "body"
    if m.before and m.after:
        fb, fa = before.funcs[m.before], after.funcs[m.after]
        if fb.steps != fa.steps:
            return "signature+body"
    return "signature"


def _sig_lines(sig: Signature, width: int = _WRAP_WIDTH) -> list[str]:
    """Return decorator lines and the definition line.

    If the definition line exceeds ``width``, use Black-style formatting with
    one parameter per line, a trailing comma, and the return annotation on the
    closing parenthesis.
    """
    lines = [*sig.decorators]
    if len(sig.text) <= width or not sig.params:
        lines.append(sig.text)
    else:
        lines.append(f"{sig.prefix}(")
        lines.extend(f"    {param}," for param in sig.params)
        lines.append(f"){sig.ret}")
    return lines


class _Palette:
    def __init__(self, enabled: bool) -> None:
        def code(c: str):
            return (lambda s: f"\x1b[{c}m{s}\x1b[0m") if enabled else (lambda s: s)

        self.add = code("32")
        self.rem = code("31")
        self.chg = code("33")
        self.dim = code("2")
        self.head = code("1;36")
        self.branch = code("35")


_STATUS_GUTTER = {"same": " ", "added": "+", "removed": "-", "changed": "~"}
