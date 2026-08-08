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

`defdiff` statically resolves calls from Python ASTs and compares the trees below public
entry points. It reports added, removed, moved, and changed definitions without
importing either revision.

Inspired by [calldiff](https://github.com/tanishqkancharla/calldiff) for TypeScript.

## Install

```bash
uv tool install .       # install from this checkout
uv run defdiff --help   # run from this checkout without installing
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
| `-e/--entry NAME` | use a specific function or method as an entry point |
| `--stat` | show definition changes without call trees |
| `--roots top\|local\|all` | choose which affected public definitions to show |
| `-d/--depth N` | set the maximum call-tree depth |
| `-U/--context N` | set the number of unchanged siblings around a change |
| `--full` | disable pruning |

Run `defdiff --help` for all options.

## Output

Each block contains an entry point, its signature, and its call tree.

- `+` / `-`: a call or branch exists in only one revision
- `~`: a matched node has a different signature, location, condition, or resolved
  target; target changes use `old → new`
- `(was pkg/old.py)`: the definition moved from this path
- `≈`: the binding was inferred
- `⤴`: the change was expanded earlier
- `▸`: the definition continues in a separate block
- `…` / `⋯ 12 more`: unchanged or depth-limited content was omitted
- `⇄`: recursion reached a definition already in the current call path

Branches are part of the tree. Conditions are used to match `if` and `elif` arms, so an
inserted branch does not cause the rest of the chain to appear changed.

## Separate paths

`--from-path` and `--to-path` restrict the two sides independently. They can compare two
packages in the same commit:

```bash
defdiff HEAD HEAD --from-path pkg_v1 --to-path pkg_v2 -e build_report
```

Definitions can match by a unique qualified-name tail such as `Class.method`, even when
their module paths differ.

Analysis is static. Dynamic dispatch, `getattr`, and decorator indirection can remain
unresolved. The `≈` mark identifies inferred bindings.

## Development

```bash
uv sync
uv run pytest
uv run ruff check src tests
```
