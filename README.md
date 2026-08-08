# defdiff

Compare Python call trees between Git revisions.

```
build_report — reports/build.py
-   def build_report(records)
+   def build_report(records, *, include_drafts: bool = False)
~ ├─ normalize()  (was reports/build.py)
- ├─ publish()
+ └─ if include_drafts
+    └─ publish()
```

`defdiff` reports changes to definitions and to the call trees below public entry
points. The report distinguishes added, removed, and moved definitions from signature,
call, and branch changes. This provides structural context for line diffs during large
refactors or ports.

Inspired by [calldiff](https://github.com/tanishqkancharla/calldiff) for TypeScript.

## Install

```bash
uv tool install defdiff   # or: uv run defdiff, inside this repo
```

Requires Python 3.14 or later and `git`. The package has no runtime dependencies.

## Usage

```bash
defdiff                        # HEAD vs working tree
defdiff main                   # main vs working tree
defdiff A B                    # two commits (also A..B, and A...B via merge base)
defdiff A B --stat             # summary of def-level changes only
defdiff A B -e Report.build -e main        # explicit entrypoints
defdiff A B -- src/pkg         # limit to paths
```

| Flag | Meaning |
|---|---|
| `-e/--entry NAME` | use `func`, `Class.method`, or `module.Class.method` as an entry point |
| `--stat` | show added, removed, moved, signature, and body changes without call trees |
| `--roots top\|local\|all` | select the highest affected public definitions (default), directly changed public definitions, or all affected public definitions |
| `-d/--depth N` | set the maximum call-tree depth (default 8) |
| `--added-depth N` | set the inline depth for added or removed subtrees (default 4) |
| `--signatures none\|entry\|changed\|all` | select which definition signatures to show (default: entries and changed definitions) |
| `-U/--context N` | keep this many unchanged siblings around each change (default 2) |
| `--full` | render complete trees without pruning, elision, or deduplication |
| `--strict` | disable unique-method-name inference |
| `--from-path P --to-path P` | restrict each revision to a separate path (see below) |

### Reading the output

Each changed entry point has a separate block. The block contains a header
(`name — file`), a signature, and a call tree with a Git-style status gutter.

- `+` / `-`: a call or branch exists in only one revision
- `~`: a matched node has a different signature, location, condition, or resolved
  target; target changes use `old → new`
- `(was pkg/old.py)`: a definition moved from the listed path
- `≈`: a binding was inferred from type evidence or a unique method name
- `⤴`: the change was expanded in an earlier block
- `▸`: an added or removed definition continues in a separate block below
- `…`: an unchanged or depth-limited subtree was omitted
- `⋯ 12 more`: the listed number of unchanged siblings was omitted; `-U` changes the
  context window
- `⇄`: recursion reached a definition already in the current call path

Branch structure includes `if`/`elif`/`else`, `for`, `while`, `try`/`except`, and
`match`/`case`. Conditions are used to match `if` and `elif` arms. Inserting an `if`
above a chain, or changing an `if` to an `elif`, does not report the rest of the chain
as added and removed. A changed condition appears as `~ if old → if new`.

### Comparing package versions

Use `--from-path` and `--to-path` to restrict the two revisions independently. This
also supports comparisons between two package versions in one commit:

```bash
defdiff HEAD HEAD --from-path pkg_v1 --to-path pkg_v2 -e build_report
```

After an exact match, definitions can match by a unique qualified-name tail such as
`Class.method`. The module path can therefore differ between matched definitions. The
comparison includes changes to decorators, signatures, calls, and branches.

## How it works

1. Sources for committed revisions are read with `git ls-tree` and one
   `git cat-file --batch` process. Working-tree sources are read from disk, including
   untracked files. The source code is not imported.
2. AST analysis records each definition's decorators, signature, and ordered call and
   branch steps. Built-in calls are omitted, `with` blocks are treated as transparent,
   and nested definitions use names such as `outer.inner`.
3. Resolution uses lexical scope, imports, re-exports through `__init__`, and method
   lookup through class bases. Type evidence can come from parameter and attribute
   annotations, local `AnnAssign` statements, constructor assignments, and classmethod
   factories. A uniquely named method can also match by suffix unless `--strict` is
   set. Calls that cannot be resolved remain as stable leaves.
4. Definition matching uses the full key first, then a unique qualified-name tail. A
   definition is directly changed when its signature or ordered steps differ. Callers
   are then followed transitively. The highest affected public definitions are the
   default entry points.
5. Call trees are expanded with cycle and depth limits. Child sequences are aligned
   with LCS. After alignment, removed and added siblings with the same method name or
   branch family are paired as one change. This avoids reporting two complete subtrees
   when only a binding or condition changed.
6. By default, unchanged subtrees are omitted and each change is expanded once. Large
   added or removed definitions continue in separate adjacent blocks. `--full` renders
   the complete trees.

Only syntax and available type evidence are analyzed. Dynamic dispatch, `getattr`, and
decorator indirection can remain unresolved. The `≈` mark identifies bindings inferred
from type evidence or a unique method name.

## Library use

```python
from defdiff import Index, load_modules, match_defs, build_call_tree, diff_entry

modules, _ = load_modules(root, snapshot, filters)
index = Index(modules)
```

The main stages are importable. The CLI calls `gitio`, `extract`, `resolve`, `compare`,
and `render` in that order.

## Development

```bash
uv sync
uv run pytest
uv run ruff check src tests
```
