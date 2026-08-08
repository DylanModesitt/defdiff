"""Data records for extraction, resolution, and comparison.

Raw records contain per-module syntax: call chains, branch structure, import
tables, and signatures. Resolved records associate raw calls with definitions
across a revision. Tree records represent expanded call trees and their
differences.

Definitions use two identifiers. Expansion and lookup use a full key such as
``module.Class.method``. Matching can also use a tail key such as
``Class.method``. Tail keys permit matching after a move between modules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

type NodeKind = Literal["call", "branch"]
type DiffStatus = Literal["same", "added", "removed", "changed"]
type BranchKind = Literal[
    "if", "elif", "else", "for", "while", "try", "except", "finally", "match", "case"
]

# A type event associates a local name with class evidence:
#   ("ann", name, annotation_text) - parameter or AnnAssign annotation
#   ("call", name, callee_parts)   - name assigned the result of a call
type TypeEvent = tuple[str, str, str | tuple[str, ...]]

type RawStep = RawCall | RawBranch
type Step = CallStep | BranchStep


@dataclass(frozen=True, slots=True)
class Signature:
    """A formatted definition line and its decorators.

    ``text`` is the canonical one-line form used for comparison. The other
    fields store the parts needed to format long signatures in Black style,
    with one parameter per line and a trailing comma.
    """

    text: str  # "def build(cls, rows: list[Row]) -> Report"
    decorators: tuple[str, ...] = ()
    prefix: str = ""  # "def build" or "async def transform[T]"
    params: tuple[str, ...] = ()  # Includes the "/" and "*" separators.
    ret: str = ""  # " -> Report" or ""

    @property
    def normalized(self) -> str:
        return " ".join((*self.decorators, self.text))


@dataclass(frozen=True, slots=True)
class RawCall:
    """A call site represented as dotted components.

    For example, ``("self", "writer", "write")`` represents
    ``self.writer.write``. The first component is empty when the receiver is a
    call result, subscript, literal, or another expression without a plain
    name.
    """

    parts: tuple[str, ...]
    text: str  # Source text of the callee expression.


@dataclass(frozen=True, slots=True)
class RawBranch:
    kind: BranchKind
    label: str
    children: tuple[RawStep, ...]


@dataclass(slots=True)
class FuncDef:
    """A definition extracted from a module before call resolution."""

    module: str
    qualname: str  # "f", "Class.method", or "outer.inner"
    name: str
    cls: str | None  # Qualified name of the enclosing class for a method.
    signature: Signature
    steps: tuple[RawStep, ...] = ()
    type_events: tuple[TypeEvent, ...] = ()
    lineno: int = 0


@dataclass(slots=True)
class ClassInfo:
    module: str
    qualname: str  # "Outer.Inner"
    bases: tuple[str, ...]  # Dotted base expressions from the source.
    lineno: int = 0
    # Type evidence from class annotations and __init__ bodies.
    attr_events: tuple[TypeEvent, ...] = ()


@dataclass(slots=True)
class Module:
    name: str  # Dotted module name, for example "acme.reports".
    path: str  # Repository-relative file path.
    is_package: bool
    imports: dict[str, str] = field(default_factory=dict)  # Local name to dotted target.
    funcs: list[FuncDef] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    dunder_all: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class CallStep:
    """A call site after resolution."""

    key: str  # Tail qualified name, ".method", or external dotted path.
    label: str  # Display label, for example "Report.build" or "json.dumps".
    target: str | None  # Full key of the resolved definition, if available.
    inferred: bool = False  # Resolved by type evidence or a unique suffix.


@dataclass(frozen=True, slots=True)
class BranchStep:
    kind: BranchKind
    label: str
    children: tuple[Step, ...]


@dataclass(slots=True)
class Func:
    """A definition and its resolved call steps."""

    full: str  # "module.Class.method"
    tail: str  # "Class.method"
    module: str
    path: str
    qualname: str
    name: str
    cls: str | None
    signature: Signature
    public: bool
    lineno: int
    steps: tuple[Step, ...] = ()
    fingerprint: str = ""


@dataclass(slots=True)
class CallNode:
    """A node in an expanded call tree."""

    key: str
    label: str
    kind: NodeKind = "call"
    full: str | None = None
    module: str | None = None
    path: str | None = None
    sig: Signature | None = None
    inferred: bool = False
    cycle: bool = False
    truncated: bool = False  # Children were omitted at the depth limit.
    children: list[CallNode] = field(default_factory=list)


@dataclass(slots=True)
class DiffNode:
    """A node in a call-tree comparison."""

    key: str
    label: str
    status: DiffStatus
    kind: NodeKind = "call"
    before_label: str | None = None  # Previous label for a changed branch or call.
    sig_before: Signature | None = None
    sig_after: Signature | None = None
    moved_from: str | None = None  # Previous path for a moved definition.
    full: str | None = None
    path: str | None = None
    inferred: bool = False
    cycle: bool = False
    truncated: bool = False
    children: list[DiffNode] = field(default_factory=list)

    @property
    def sig_changed(self) -> bool:
        return (
            self.sig_before is not None
            and self.sig_after is not None
            and self.sig_before.normalized != self.sig_after.normalized
        )
