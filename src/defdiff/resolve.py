"""Resolve raw call chains against definitions in one revision.

Resolution uses these sources in order:

1. Lexical scope: nested defs, module functions and classes, and imports.
   Import resolution follows re-export chains through package ``__init__``
   modules.
2. ``self`` and ``cls``: method lookup through base classes.
3. Type evidence: parameter annotations, local ``AnnAssign`` statements,
   constructor assignments, and annotated ``self.<attr>`` receivers.
4. Unique-method-name inference: when exactly one indexed method has the
   requested name, its qualified-name suffix is used. The ``strict`` option
   disables this source.

Calls that cannot be resolved are retained as leaves. Their keys use
``.method`` or an external dotted path so that comparisons remain stable.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from .model import (
    BranchStep,
    CallStep,
    ClassInfo,
    Func,
    FuncDef,
    Module,
    RawBranch,
    RawCall,
    Step,
)

_NAME_RE = re.compile(r"[A-Za-z_][\w.]*")
_CTORISH_RE = re.compile(r"^(from_|build|create|make)")


class Index:
    """Definitions and resolved call steps for one revision."""

    def __init__(self, modules: list[Module], *, strict: bool = False) -> None:
        self.strict = strict
        self.modules: dict[str, Module] = {m.name: m for m in modules}
        self.funcs: dict[str, Func] = {}
        self.classes: dict[str, ClassInfo] = {}
        self.class_methods: dict[str, dict[str, str]] = defaultdict(dict)
        self.by_tail: dict[str, list[str]] = defaultdict(list)
        self.by_method: dict[str, list[str]] = defaultdict(list)
        # Full class key to attribute name to full class key.
        self._attr_types: dict[str, dict[str, str]] = {}
        self._raw: dict[str, tuple[FuncDef, Module]] = {}

        for mod in modules:
            for ci in mod.classes:
                self.classes[f"{mod.name}.{ci.qualname}"] = ci
            for fd in mod.funcs:
                full = f"{mod.name}.{fd.qualname}"
                self._raw[full] = (fd, mod)
                func = Func(
                    full=full,
                    tail=fd.qualname,
                    module=mod.name,
                    path=mod.path,
                    qualname=fd.qualname,
                    name=fd.name,
                    cls=fd.cls,
                    signature=fd.signature,
                    public=self._is_public(mod, fd.qualname),
                    lineno=fd.lineno,
                )
                self.funcs[full] = func
                self.by_tail[fd.qualname].append(full)
                if fd.cls is not None:
                    self.class_methods[f"{mod.name}.{fd.cls}"][fd.name] = full
                    if not fd.name.startswith("__"):
                        self.by_method[fd.name].append(full)

        for full, (fd, mod) in self._raw.items():
            func = self.funcs[full]
            local_types = self._local_types(fd, mod)
            resolved: list[Step] = []
            for rs in fd.steps:
                step = self._resolve_step(rs, fd, mod, local_types)
                if step is not None:
                    resolved.append(step)
            func.steps = _squelch_test_echoes(tuple(resolved))
        for func in self.funcs.values():
            func.fingerprint = _fingerprint(func)

    def resolve_entry(self, entry: str) -> list[str]:
        """Resolve a user-supplied entry name to candidate full keys."""
        entry = entry.removesuffix("()")
        if entry in self.funcs:
            return [entry]
        if entry in self.classes:
            init = self.class_methods.get(entry, {}).get("__init__")
            return [init] if init else []
        if entry in self.by_tail:
            return list(self.by_tail[entry])
        last = entry.split(".")[-1]
        cands = [
            full
            for full in self.funcs
            if full.endswith(f".{entry}") or self.funcs[full].tail == entry
        ]
        if cands:
            return cands
        return list(self.by_method.get(last, []))

    def _is_public(self, mod: Module, qualname: str) -> bool:
        top = qualname.split(".")[0]
        if mod.dunder_all is not None and "." not in qualname:
            return top in mod.dunder_all
        parts = [*mod.name.split("."), *qualname.split(".")]
        return not any(p.startswith("_") for p in parts)

    def _resolve_dotted(self, dotted: str, depth: int = 0) -> tuple[str, str] | None:
        """Resolve a dotted path to its kind and full key, following re-exports."""
        if depth > 12:
            return None
        if dotted in self.funcs:
            return ("func", dotted)
        if dotted in self.classes:
            return ("class", dotted)
        base, _, last = dotted.rpartition(".")
        if base in self.classes:
            found = self._lookup_method(base, last)
            if found:
                return ("func", found)
        parts = dotted.split(".")
        for i in range(len(parts) - 1, 0, -1):
            mod = self.modules.get(".".join(parts[:i]))
            if mod is None:
                continue
            target = mod.imports.get(parts[i])
            if target:
                return self._resolve_dotted(".".join([target, *parts[i + 1 :]]), depth + 1)
            break
        return None

    def _lookup_method(
        self, class_full: str, name: str, seen: set[str] | None = None
    ) -> str | None:
        seen = seen if seen is not None else set()
        if class_full in seen:
            return None
        seen.add(class_full)
        found = self.class_methods.get(class_full, {}).get(name)
        if found:
            return found
        ci = self.classes.get(class_full)
        if ci is None:
            return None
        mod = self.modules.get(ci.module)
        for base in ci.bases:
            base_full = self._class_from_text(base, mod) if mod else None
            if base_full:
                found = self._lookup_method(base_full, name, seen)
                if found:
                    return found
        return None

    def _class_from_text(self, text: str, mod: Module) -> str | None:
        """Resolve an annotation or base expression to a full class key if possible."""
        t = text.strip().strip("'\"")
        t = t.split("|")[0].strip()
        head = t.split("[")[0].strip()
        if head in ("Optional", "Union", "typing.Optional", "typing.Union") and "[" in t:
            inner = t[t.index("[") + 1 : t.rindex("]")]
            return self._class_from_text(inner.split(",")[0], mod)
        if not _NAME_RE.fullmatch(head):
            return None
        return self._class_from_parts(tuple(head.split(".")), mod)

    def _class_from_parts(self, parts: tuple[str, ...], mod: Module) -> str | None:
        head, rest = parts[0], parts[1:]
        candidates = []
        local = f"{mod.name}.{'.'.join(parts)}"
        candidates.append(local)
        if head in mod.imports:
            candidates.append(".".join([mod.imports[head], *rest]))
        for cand in candidates:
            resolved = self._resolve_dotted(cand)
            if resolved and resolved[0] == "class":
                return resolved[1]
            if resolved and resolved[0] == "func":
                # Treat a constructor-like classmethod as returning its class.
                func = self.funcs[resolved[1]]
                if func.cls is not None and (
                    "@classmethod" in func.signature.decorators or _CTORISH_RE.match(func.name)
                ):
                    return f"{func.module}.{func.cls}"
        return None

    def _attr_types_for(self, class_full: str) -> dict[str, str]:
        cached = self._attr_types.get(class_full)
        if cached is not None:
            return cached
        # Cache an empty result before recursive base-class lookup to prevent cycles.
        self._attr_types[class_full] = {}
        types: dict[str, str] = {}
        ci = self.classes.get(class_full)
        if ci is not None:
            mod = self.modules.get(ci.module)
            if mod is not None:
                for base in ci.bases:
                    base_full = self._class_from_text(base, mod)
                    if base_full:
                        types.update(self._attr_types_for(base_full))
                for kind, attr, evidence in ci.attr_events:
                    resolved = self._type_from_event(kind, evidence, mod)
                    if resolved:
                        types[attr] = resolved
        self._attr_types[class_full] = types
        return types

    def _type_from_event(
        self, kind: str, evidence: str | tuple[str, ...], mod: Module
    ) -> str | None:
        if kind == "ann":
            assert isinstance(evidence, str)
            return self._class_from_text(evidence, mod)
        assert isinstance(evidence, tuple)
        if not evidence or evidence[0] == "":
            return None
        return self._class_from_parts(evidence, mod)

    def _local_types(self, fd: FuncDef, mod: Module) -> dict[str, str]:
        types: dict[str, str] = {}
        for kind, name, evidence in fd.type_events:
            resolved = self._type_from_event(kind, evidence, mod)
            if resolved:
                types[name] = resolved
            elif name in types:
                # Remove earlier type evidence after assignment to an unknown type.
                del types[name]
        return types

    def _resolve_step(
        self,
        raw: RawCall | RawBranch,
        fd: FuncDef,
        mod: Module,
        local_types: dict[str, str],
    ) -> Step | None:
        if isinstance(raw, RawBranch):
            children: list[Step] = []
            for child in raw.children:
                step = self._resolve_step(child, fd, mod, local_types)
                if step is not None:
                    children.append(step)
            return BranchStep(kind=raw.kind, label=raw.label, children=tuple(children))
        return self._resolve_call(raw, fd, mod, local_types)

    def _resolve_call(
        self, raw: RawCall, fd: FuncDef, mod: Module, local_types: dict[str, str]
    ) -> CallStep | None:
        parts = raw.parts
        head = parts[0]

        if head == "":
            if len(parts) == 1:
                # No stable key exists for a call on a call or subscript result.
                return None
            return self._method_fallback(parts[-1], raw.text)

        if len(parts) == 1:
            return self._resolve_bare(head, raw, fd, mod, local_types)

        # Resolve self.method and cls.method from the enclosing class.
        if head in ("self", "cls") and fd.cls is not None:
            class_full = f"{mod.name}.{fd.cls}"
            if len(parts) == 2:
                found = self._lookup_method(class_full, parts[1])
                if found:
                    return self._step_for(found, raw.text)
            elif len(parts) == 3:
                attr_type = self._attr_types_for(class_full).get(parts[1])
                if attr_type:
                    found = self._lookup_method(attr_type, parts[2])
                    if found:
                        return self._step_for(found, raw.text, inferred=True)
            return self._method_fallback(parts[-1], raw.text)

        # Resolve a typed local receiver, for example writer.write() when
        # writer has type JsonWriter.
        if head in local_types and len(parts) == 2:
            found = self._lookup_method(local_types[head], parts[1])
            if found:
                return self._step_for(found, raw.text, inferred=True)

        # Resolve dotted paths through local classes, imports, and module names.
        dotted = None
        if f"{mod.name}.{head}" in self.classes:
            dotted = f"{mod.name}.{'.'.join(parts)}"
        elif head in mod.imports:
            dotted = ".".join([mod.imports[head], *parts[1:]])
        if dotted:
            resolved = self._resolve_dotted(dotted)
            if resolved is not None:
                kind, full = resolved
                if kind == "func":
                    return self._step_for(full, raw.text)
                return self._ctor_step(full, raw.text)
            return CallStep(key=dotted, label=raw.text, target=None)

        return self._method_fallback(parts[-1], raw.text)

    def _resolve_bare(
        self,
        name: str,
        raw: RawCall,
        fd: FuncDef,
        mod: Module,
        local_types: dict[str, str],
    ) -> CallStep | None:
        # Check nested definitions in the current and enclosing functions.
        qual_parts = fd.qualname.split(".")
        for i in range(len(qual_parts), 0, -1):
            cand = f"{mod.name}.{'.'.join(qual_parts[:i])}.{name}"
            if cand in self.funcs:
                return self._step_for(cand, raw.text)
        if f"{mod.name}.{name}" in self.funcs:
            return self._step_for(f"{mod.name}.{name}", raw.text)
        if f"{mod.name}.{name}" in self.classes:
            return self._ctor_step(f"{mod.name}.{name}", raw.text)
        if name in local_types:
            # Treat a typed callable local, such as a factory variable, as its class.
            return self._ctor_step(local_types[name], raw.text)
        if name in mod.imports:
            resolved = self._resolve_dotted(mod.imports[name])
            if resolved is not None:
                kind, full = resolved
                if kind == "func":
                    return self._step_for(full, raw.text)
                return self._ctor_step(full, raw.text)
            return CallStep(key=mod.imports[name], label=raw.text, target=None)
        return CallStep(key=name, label=raw.text, target=None)

    def _step_for(self, full: str, text: str, *, inferred: bool = False) -> CallStep:
        func = self.funcs[full]
        return CallStep(key=func.tail, label=func.tail, target=full, inferred=inferred)

    def _ctor_step(self, class_full: str, text: str) -> CallStep:
        ci = self.classes[class_full]
        init = self._lookup_method(class_full, "__init__")
        return CallStep(key=ci.qualname, label=ci.qualname, target=init)

    def _method_fallback(self, method: str, text: str) -> CallStep:
        if not self.strict and not method.startswith("__"):
            cands = self.by_method.get(method, [])
            if len(cands) == 1:
                func = self.funcs[cands[0]]
                return CallStep(key=func.tail, label=func.tail, target=cands[0], inferred=True)
        return CallStep(key=f".{method}", label=text, target=None)


def _squelch_test_echoes(steps: tuple[Step, ...]) -> tuple[Step, ...]:
    """Omit unresolved calls repeated in an adjacent branch label.

    AST extraction records ``self._lock.acquire`` once as a call and again in
    the label for ``if not self._lock.acquire():``. If the call has no resolved
    target, its separate line provides no additional information.
    """
    out: list[Step] = []
    for i, s in enumerate(steps):
        if isinstance(s, BranchStep):
            children = _squelch_test_echoes(s.children)
            while (
                children
                and isinstance(children[0], CallStep)
                and children[0].target is None
                and children[0].label in s.label
            ):
                children = children[1:]
            out.append(BranchStep(kind=s.kind, label=s.label, children=children))
            continue
        if isinstance(s, CallStep) and s.target is None:
            j = i
            while j < len(steps) and isinstance(steps[j], CallStep):
                j += 1
            if j < len(steps):
                nxt = steps[j]
                if isinstance(nxt, BranchStep) and s.label in nxt.label:
                    continue
        out.append(s)
    return tuple(out)


def _fingerprint(func: Func) -> str:
    def ser(steps: tuple[Step, ...]) -> str:
        out = []
        for s in steps:
            if isinstance(s, CallStep):
                out.append(s.key)
            else:
                out.append(f"({s.kind}:{s.label}{ser(s.children)})")
        return "[" + ",".join(out) + "]"

    payload = func.signature.normalized + "\n" + ser(func.steps)
    return hashlib.sha1(payload.encode()).hexdigest()[:16]
