"""Read Python source from Git revisions.

A revision can be a commit or the working tree. Commit contents are read with
``git ls-tree`` and one ``git cat-file --batch`` process. Working-tree
contents are read from disk and include untracked files.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
import sys
from dataclasses import dataclass

from .extract import extract_module, module_name_for_path
from .model import Module

WORKTREE = "WORKTREE"


@dataclass(frozen=True, slots=True)
class Snapshot:
    kind: str  # "commit" or "worktree"
    ref: str

    def describe(self) -> str:
        return "worktree" if self.kind == "worktree" else self.ref


def resolve_snapshots(from_ref: str | None, to_ref: str | None) -> tuple[Snapshot, Snapshot]:
    """Interpret revision arguments, including ``a..b`` and ``a...b`` ranges."""
    if from_ref and to_ref is None:
        if "..." in from_ref:
            a, _, b = from_ref.partition("...")
            return Snapshot("commit", f"{a}...{b}"), _snap(b)
        if ".." in from_ref:
            a, _, b = from_ref.partition("..")
            return _snap(a), _snap(b)
    if from_ref is None:
        return Snapshot("commit", "HEAD"), Snapshot("worktree", WORKTREE)
    if to_ref is None:
        return _snap(from_ref), Snapshot("worktree", WORKTREE)
    return _snap(from_ref), _snap(to_ref)


def repo_root(cwd: str) -> str:
    return _git(cwd, "rev-parse", "--show-toplevel").strip()


def resolve_commit(root: str, snap: Snapshot) -> Snapshot:
    """Verify a revision and resolve a three-dot range to its merge base."""
    if snap.kind != "commit":
        return snap
    if "..." in snap.ref:
        a, _, b = snap.ref.partition("...")
        base = _git(root, "merge-base", a, b or "HEAD").strip()
        return Snapshot("commit", base)
    _git(root, "rev-parse", "--verify", f"{snap.ref}^{{commit}}")
    return snap


def load_modules(root: str, snap: Snapshot, filters: list[str]) -> tuple[list[Module], int]:
    """Extract Python modules from a revision.

    Return the modules and the number of parse failures.
    """
    files = list_py_files(root, snap, filters)
    sources = read_sources(root, snap, files)
    modules: list[Module] = []
    failures = 0
    for path, source in sources.items():
        name, is_package = module_name_for_path(path)
        try:
            modules.append(extract_module(name, path, source, is_package=is_package))
        except SyntaxError as err:
            failures += 1
            print(f"warn: failed to parse {path} @ {snap.describe()}: {err}", file=sys.stderr)
    return modules, failures


def list_py_files(root: str, snap: Snapshot, filters: list[str]) -> list[str]:
    if snap.kind == "worktree":
        raw = _git(root, "ls-files", "-co", "--exclude-standard", "-z")
        out = []
        for path in sorted({p for p in raw.split("\0") if p}):
            if path_matches(path, filters) and os.path.exists(os.path.join(root, path)):
                out.append(path)
        return out
    raw = _git(root, "ls-tree", "-r", "--name-only", "-z", snap.ref)
    return [p for p in sorted({p for p in raw.split("\0") if p}) if path_matches(p, filters)]


def read_sources(root: str, snap: Snapshot, files: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if snap.kind == "worktree":
        for path in files:
            try:
                with open(os.path.join(root, path), encoding="utf-8", errors="replace") as fh:
                    out[path] = fh.read()
            except OSError:
                continue
        return out
    reader = _BlobReader(root)
    try:
        for path in files:
            blob = reader.read(f"{snap.ref}:{path}")
            if blob is not None:
                out[path] = blob.decode("utf-8", errors="replace")
    finally:
        reader.close()
    return out


def path_matches(path: str, filters: list[str]) -> bool:
    if not path.endswith(".py"):
        return False
    if not filters:
        return True
    for f in filters:
        f = f.rstrip("/")
        if "*" in f or "?" in f:
            if fnmatch.fnmatch(path, f):
                return True
        elif path == f or path.startswith(f + "/"):
            return True
    return False


def _snap(ref: str) -> Snapshot:
    if not ref or ref == WORKTREE:
        return Snapshot("worktree", WORKTREE)
    return Snapshot("commit", ref)


def _git(root: str, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


class _BlobReader:
    """Reuse one ``git cat-file --batch`` process for multiple blob reads."""

    def __init__(self, root: str) -> None:
        self.proc = subprocess.Popen(
            ["git", "-C", root, "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def read(self, spec: str) -> bytes | None:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(spec.encode() + b"\n")
        self.proc.stdin.flush()
        header = self.proc.stdout.readline().decode()
        if header.endswith("missing\n") or len(header.split()) != 3:
            return None
        size = int(header.split()[2])
        blob = self.proc.stdout.read(size)
        self.proc.stdout.read(1)
        return blob

    def close(self) -> None:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        self.proc.wait(timeout=5)
