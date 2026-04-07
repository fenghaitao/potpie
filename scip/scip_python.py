"""
scip_python.py — build document records from a .scip index produced by scip-python.
"""
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

_SCIP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_SCIP_DIR))

_scip_pb2_path = _SCIP_DIR / "scip_pb2.py"
if not _scip_pb2_path.exists():
    raise FileNotFoundError(
        f"scip_pb2.py not found in {_SCIP_DIR}. "
        f"Run 'bash scip/generate_pb2.sh' to generate it, or ensure it's included in your deployment."
    )

import scip_pb2  # noqa: E402

ROLE_DEFINITION = scip_pb2.SymbolRole.Value("Definition")

@dataclass
class SymbolLocation:
    """A symbol occurrence with start/end line info."""
    symbol: str
    line: int
    end_line: int = 0
    kind: str = "unknown"

@dataclass
class Relationship:
    """A directed relationship between two symbols."""
    kind: str
    source: str
    target: str
    line: int = 0
    end_line: int = 0


@dataclass
class DocumentRecord:
    """All occurrences found in a single source file."""
    relative_path: str
    definitions: List[SymbolLocation] = field(default_factory=list)
    references: List[Relationship] = field(default_factory=list)

def _end_line_from_range(r) -> int:
    if len(r) >= 4:
        return r[2]
    if len(r) >= 3:
        return r[0]
    return -1


def load_index(scip_path: str) -> scip_pb2.Index:
    with open(scip_path, "rb") as f:
        idx = scip_pb2.Index()
        idx.ParseFromString(f.read())
    return idx


def symbol_to_kind(sym: str) -> str:
    """Return a human-friendly kind for a given symbol string."""
    descriptors = sym.rsplit(" ", 1)[-1]
    if sym.endswith("()."):
        return "function"
    if sym.endswith("#"):
        return "class"
    return "unknown"


# Matches one descriptor segment: backtick-escaped name OR plain name, followed by suffix chars
_DESCRIPTOR_RE = re.compile(r'`([^`]+)`([/#.()\:]*)|([^`/#.()\:\s]+)([/#.()\:]*)')

def short_name(sym: str) -> tuple[str | None, str | None, str | None, str]:
    """Extract (namespace, class_name, func_name, complete_name) from a SCIP symbol string.

    Parses the <descriptors> portion (last space-separated field) left to right.
    complete_name is namespace, class_name, func_name joined with "." (None parts skipped).

    Examples:
        '... `ns`/A#'                -> ('ns', 'A', None, 'ns.A')
        '... `ns`/A#B#'              -> ('ns', 'A', 'B', 'ns.A.B')        # nested class
        '... `ns`/A#B#C#'            -> ('ns', 'A.B', 'C', 'ns.A.B.C')    # nested class
        '... `ns`/A#func().'         -> ('ns', 'A', 'func', 'ns.A.func')
        '... `ns`/A#B#C#func().'     -> ('ns', 'A.B.C', 'func', 'ns.A.B.C.func')
    """
    descriptors = sym.rsplit(" ", 1)[-1]
    descriptors = descriptors.replace('`', '')

    namespace: str | None = None
    class_name: str | None = None
    func_name: str | None = None

    others = descriptors
    if "/" in others:
        namespace, others = others.split('/', 1)
    # Split on '#' to get all hash-delimited segments (trailing '#' yields empty last element)
    hash_parts = [p for p in others.split('#') if p]
    if others.endswith('().'):
        # e.g. A#B#C#func(). -> class=A.B.C, func=func
        func_name = others.rsplit('#', 1)[-1].replace('().', '')
        if hash_parts:
            class_name = ".".join(hash_parts[:-1])
    elif others.endswith('#'):
        if len(hash_parts) == 1:
            # e.g. A# -> class=A, func=None
            class_name = hash_parts[0]
        else:
            # e.g. A#B#C# -> class=A.B, func=C
            class_name = ".".join(hash_parts[:-1])
            func_name = hash_parts[-1]

    complete_name = ".".join(p for p in (namespace, class_name, func_name) if p)
    return (namespace, class_name, func_name, complete_name)


def build_document_records(index: scip_pb2.Index, debug: bool = False) -> Dict[str, DocumentRecord]:
    """Return a dict mapping relative_path -> DocumentRecord."""
    records: Dict[str, DocumentRecord] = {}
    seen_symbols = {}
    pending_imports = {}

    for doc in index.documents:
        for sym in doc.symbols:
            k = symbol_to_kind(sym.symbol)
            if k == "unknown":
                continue
            ident = short_name(sym.symbol)[3]
            _extends = []
            if k == "class" and sym.relationships:
                for rel in sym.relationships:
                    if rel.is_implementation:
                        _extends.append(short_name(rel.symbol)[3])
            seen_symbols[ident] = (k, _extends, doc.relative_path)
    if debug:
        print(f"Indexed {len(seen_symbols)} symbols across {len(index.documents)} documents.")

    for doc in index.documents:
        record = DocumentRecord(relative_path=doc.relative_path)
        sorted_occs = sorted(doc.occurrences,
                             key=lambda o: (o.range[0], \
                                            -o.enclosing_range[2] if o.enclosing_range and len(o.enclosing_range)==4 \
                                                else -o.range[2] if len(o.range)==4 else -o.range[0]))

        pending_imports[doc.relative_path] = set()
        for occ in sorted_occs:
            namespace, class_name, func_name, ident = short_name(occ.symbol)
            loc_type = symbol_to_kind(occ.symbol)
            start_line = occ.range[0] if occ.range else 0
            if occ.enclosing_range:
                end_line = _end_line_from_range(occ.enclosing_range)
            else:
                end_line = _end_line_from_range(occ.range)

            if occ.symbol_roles & ROLE_DEFINITION:
                if loc_type not in ("class", "function"):
                    continue
                loc = SymbolLocation(
                    symbol=ident,
                    line=start_line,
                    end_line=end_line,
                    kind=loc_type
                )
                record.definitions.append(loc)
                if class_name is not None:
                    parent = f"{namespace}.{class_name}" if namespace else class_name
                    if parent:
                        record.references.append(
                            Relationship(
                                source=parent,
                                target=ident,
                                kind="contains",
                                line=start_line,
                                end_line=end_line
                            ))

                if ident in seen_symbols:
                    _extends = seen_symbols[ident][1]
                    if _extends:
                        for ext in _extends:
                            if ext in seen_symbols:
                                record.references.append(
                                    Relationship(
                                        source=ident,
                                        target=ext,
                                        kind="extends",
                                        line=start_line,
                                        end_line=end_line
                                    ))
                                if seen_symbols[ext][2] != doc.relative_path:
                                    pending_imports[doc.relative_path].add(seen_symbols[ext][2])
            else:
                last_def = record.definitions[-1] if record.definitions else None
                if loc_type == "function" and last_def and last_def.kind == "function":
                    record.references.append(
                        Relationship(
                            source=last_def.symbol,
                            target=ident,
                            kind="function_call",
                            line=start_line,
                            end_line=end_line
                        ))
                    if ident in seen_symbols and seen_symbols[ident][2] != doc.relative_path:
                        pending_imports[doc.relative_path].add(seen_symbols[ident][2])
        records[doc.relative_path] = record

    for rpath, imports in pending_imports.items():
        if imports:
            record = records[rpath]
            for imp in imports:
                record.references.append(
                    Relationship(
                        source=rpath,
                        target=imp,
                        kind="imports",
                        line=0,
                        end_line=0
                    )
                )

    if debug:
        from collections import defaultdict
        report_lines = []
        def _p(line=""):
            report_lines.append(line)

        for rec in records.values():
            defs = {}
            refs = defaultdict(list)
            for d in rec.definitions:
                defs.setdefault(d.kind, []).append(d)
            for r in rec.references:
                refs.setdefault(r.kind, []).append(r)

            _p(f"── {rec.relative_path} ──")
            for kind, def_list in defs.items():
                _p(f"  Definitions ({kind}, {len(def_list)}):")
                for d in def_list:
                    _p(f"    [{d.kind:<13}] {d.symbol}"
                       f"  (line {d.line + 1}-{d.end_line + 1})")
            for kind, ref_list in refs.items():
                _p(f"  References ({kind}, {len(ref_list)}):")
                for r in ref_list:
                    _p(f"    [{r.kind:<13}] {r.target}"
                       f"  (line {r.line + 1})  source={r.source!r}")

        out_path = "./scip_python.out"
        with open(out_path, "w") as _f:
            _f.write("\n".join(report_lines) + "\n")
        print(f"Report written to {out_path}")

    return records
