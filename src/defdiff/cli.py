"""Command-line interface for call-tree comparisons."""

from __future__ import annotations

import argparse
import os
import sys
from collections import deque

from .compare import (
    DEFAULT_DEPTH,
    DefMatch,
    build_call_tree,
    diff_entry,
    infer_entries,
    is_test_path,
    match_defs,
    resolve_explicit_entries,
)
from .gitio import load_modules, path_matches, repo_root, resolve_commit, resolve_snapshots
from .render import Renderer, RenderOptions, render_stat
from .resolve import Index


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    paths: list[str] = []
    if "--" in argv:
        split = argv.index("--")
        argv, paths = argv[:split], argv[split + 1 :]

    args = _parser().parse_args(argv)
    color = not args.no_color and sys.stdout.isatty() and not os.environ.get("NO_COLOR")

    try:
        root = repo_root(args.repo)
    except RuntimeError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2

    filters = [_normalize_path(p, root) for p in paths]

    try:
        snap_from, snap_to = resolve_snapshots(args.from_ref, args.to_ref)
        snap_from = resolve_commit(root, snap_from)
        snap_to = resolve_commit(root, snap_to)
    except RuntimeError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2

    filters_from = [_normalize_path(p, root) for p in args.from_path] or filters
    filters_to = [_normalize_path(p, root) for p in args.to_path] or filters

    modules_before, _ = load_modules(root, snap_from, filters_from)
    modules_after, _ = load_modules(root, snap_to, filters_to)
    before = Index(modules_before, strict=args.strict)
    after = Index(modules_after, strict=args.strict)

    cs = match_defs(before, after)

    if args.stat:
        print(f"defdiff {snap_from.describe()} → {snap_to.describe()}\n")
        print(render_stat(cs, before, after, color=color))
        return 0

    entry_paths = [_normalize_path(p, root) for p in args.entry_path]

    def in_entry_paths(m: DefMatch) -> bool:
        if not entry_paths:
            return True
        fa = after.funcs.get(m.after) if m.after else None
        fb = before.funcs.get(m.before) if m.before else None
        return any(path_matches(f.path, entry_paths) for f in (fa, fb) if f is not None)

    try:
        if args.entry:
            entries = resolve_explicit_entries(args.entry, before, after, cs)
        else:
            entries = [
                m for m in infer_entries(before, after, cs, mode=args.roots) if in_entry_paths(m)
            ]
    except LookupError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    if not entries and not cs.interesting():
        print(f"no call tree changes between {snap_from.describe()} and {snap_to.describe()}")
        return 0

    options = RenderOptions(
        color=color,
        sig_mode=args.signatures,
        context=args.context,
        full=args.full,
        added_depth=args.added_depth,
    )
    renderer = Renderer(options)

    print(f"defdiff {snap_from.describe()} → {snap_to.describe()}")
    printed = 0

    def order_key(m: DefMatch) -> tuple[bool, str, int]:
        f = (after.funcs.get(m.after) if m.after else None) or before.funcs.get(m.before)
        return (is_test_path(f.path), f.path, f.lineno) if f else (False, "", 0)

    queue = deque(entries)
    queued = {m.canon for m in entries}
    while queue:
        match = queue.popleft()
        block = _entry_block(match, before, after, args.depth, renderer, always=bool(args.entry))
        if block:
            print()
            print(block)
            printed += 1
        if args.entry:
            continue
        # Queue depth-limited definitions immediately after the entry in which
        # they first appear. This keeps related definitions adjacent.
        pending = [
            cs.by_canon[f] for f in renderer.uncovered() if f in cs.by_canon and f not in queued
        ]
        pending.sort(key=order_key)
        for pm in reversed(pending):
            queue.appendleft(pm)
            queued.add(pm.canon)

    # Render direct changes as additional roots when depth limits or
    # private-only paths prevent them from appearing in an earlier entry.
    leftovers = [
        m
        for m in cs.interesting()
        if m.status != "moved"
        and m.canon not in renderer.rendered_fulls
        and not any(m.canon == e.canon for e in entries)
        and in_entry_paths(m)
    ]
    if not args.entry and leftovers:
        extra_printed = False
        for match in leftovers:
            block = _entry_block(match, before, after, args.depth, renderer)
            if block:
                if not extra_printed:
                    print("\n· changed definitions not shown above:")
                    extra_printed = True
                print()
                print(block)
                printed += 1

    if printed == 0:
        print(f"\nno call tree changes between {snap_from.describe()} and {snap_to.describe()}")
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="defdiff",
        description="Compare Python call trees between Git revisions.",
        epilog="With no revisions, compare HEAD with the working tree. With one "
        "revision, compare it with the working tree. With two revisions or A..B, "
        "compare the named revisions. A...B starts at their merge base. Use -- PATH "
        "to restrict the comparison to a path.",
    )
    p.add_argument("from_ref", nargs="?", metavar="FROM", help="starting revision or range")
    p.add_argument("to_ref", nargs="?", metavar="TO", help="ending revision")
    p.add_argument(
        "-e",
        "--entry",
        action="append",
        default=[],
        metavar="NAME",
        help="entry point: func, Class.method, or module.Class.method; repeatable",
    )
    p.add_argument(
        "--roots",
        choices=["top", "local", "all"],
        default="top",
        help="automatic entry selection: highest affected public definitions (top), "
        "directly changed public definitions (local), or all affected public "
        "definitions (all)",
    )
    p.add_argument(
        "-d",
        "--depth",
        type=int,
        default=DEFAULT_DEPTH,
        help="maximum call-tree depth (default: 8)",
    )
    p.add_argument(
        "--added-depth",
        type=int,
        default=4,
        help="inline depth for added or removed subtrees before a separate entry "
        "(default: 4)",
    )
    p.add_argument(
        "--signatures",
        choices=["none", "entry", "changed", "all"],
        default="changed",
        help="signatures to show (default: entry points and changed definitions)",
    )
    p.add_argument(
        "-U",
        "--context",
        type=int,
        default=2,
        help="unchanged siblings to keep around each change (default: 2)",
    )
    p.add_argument("--full", action="store_true", help="render complete trees without pruning")
    p.add_argument(
        "--stat", action="store_true", help="show only a summary of definition changes"
    )
    p.add_argument(
        "--strict",
        action="store_true",
        help="disable unique-method-name inference",
    )
    p.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    p.add_argument("-C", "--repo", default=".", metavar="DIR", help="repository directory")
    p.add_argument(
        "--from-path",
        action="append",
        default=[],
        metavar="PATH",
        help="restrict the FROM revision to these paths",
    )
    p.add_argument(
        "--to-path",
        action="append",
        default=[],
        metavar="PATH",
        help="restrict the TO revision to these paths",
    )
    p.add_argument(
        "--entry-path",
        action="append",
        default=[],
        metavar="PATH",
        help="report only entries under these paths; the full revision remains "
        "indexed so calls outside the paths can still be resolved",
    )
    return p


def _entry_block(
    match: DefMatch,
    before: Index,
    after: Index,
    depth: int,
    renderer: Renderer,
    *,
    always: bool = False,
) -> str | None:
    tree_before = build_call_tree(match.before, before, depth) if match.before is not None else None
    tree_after = build_call_tree(match.after, after, depth) if match.after is not None else None
    diff = diff_entry(tree_before, tree_after)
    if diff is None:
        return None
    return renderer.render_entry(match, diff, after, before, always=always)


def _normalize_path(path: str, root: str) -> str:
    rel = os.path.relpath(os.path.abspath(path), root)
    if rel.startswith(".."):
        return path.rstrip("/")
    return rel


if __name__ == "__main__":
    raise SystemExit(main())
