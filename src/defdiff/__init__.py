"""Compare Python call trees between Git revisions.

Definitions and call steps are extracted statically from each revision.
Public entry points are expanded into call trees and compared structurally.
Definitions can match after a move between modules. Signature changes are
reported separately.
"""

from .compare import (
    build_call_tree,
    diff_entry,
    diff_trees,
    infer_entries,
    match_defs,
    resolve_explicit_entries,
    tree_has_changes,
)
from .extract import extract_module, module_name_for_path
from .gitio import Snapshot, load_modules, repo_root, resolve_snapshots
from .render import Renderer, RenderOptions, render_stat
from .resolve import Index

__version__ = "0.1.0"

__all__ = [
    "Index",
    "RenderOptions",
    "Renderer",
    "Snapshot",
    "build_call_tree",
    "diff_entry",
    "diff_trees",
    "extract_module",
    "infer_entries",
    "load_modules",
    "match_defs",
    "module_name_for_path",
    "render_stat",
    "repo_root",
    "resolve_explicit_entries",
    "resolve_snapshots",
    "tree_has_changes",
]
