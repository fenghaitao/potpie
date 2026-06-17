"""
scip_clang.py — build document records from a .scip index produced by scip-clang.

Follows the same pattern as scip_python.py: parses the SCIP protobuf index
and produces DocumentRecord objects (definitions + references) that
parsing_repomap.py can consume via _scip_tags_for_cpp().

scip-clang indexes C/C++ files (.c, .cpp, .cc, .cxx, .h, .hpp) using
Clang's AST to produce compiler-accurate symbol resolution.
"""
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_SCIP_DIR = Path(__file__).resolve().parent
if str(_SCIP_DIR) not in sys.path:
    sys.path.insert(0, str(_SCIP_DIR))

_scip_pb2_path = _SCIP_DIR / "scip_pb2.py"
if not _scip_pb2_path.exists():
    raise FileNotFoundError(
        f"scip_pb2.py not found in {_SCIP_DIR}. "
        f"Run 'bash scip/generate_pb2.sh' to generate it, or ensure it's included in your deployment."
    )

import scip_pb2  # noqa: E402

ROLE_DEFINITION = scip_pb2.SymbolRole.Value("Definition")
ROLE_IMPORT = scip_pb2.SymbolRole.Value("Import")

# C/C++ file extensions handled by scip-clang
CPP_EXTENSIONS = frozenset({".c", ".cpp", ".cc", ".cxx", ".h", ".hpp"})


@dataclass
class SymbolLocation:
    """A symbol occurrence with start/end line info."""
    symbol: str
    line: int
    end_line: int = 0
    kind: str = "unknown"
    text: str = ""  # Optional: source code text for this symbol occurrence (not populated by default)


@dataclass
class Relationship:
    """A directed relationship between two symbols."""
    kind: str
    source: str
    target: str
    line: int = 0
    end_line: int = 0
    text: str = ""  # Optional: source code text for this relationship occurrence (not populated by default)

@dataclass
class DocumentRecord:
    """All occurrences found in a single source file."""
    relative_path: str
    definitions: List[SymbolLocation] = field(default_factory=list)
    references: List[Relationship] = field(default_factory=list)


def _end_line_from_range(r) -> int:
    """Extract end line from a SCIP range array.

    SCIP ranges: [start_line, start_col, end_col] (same line)
    or [start_line, start_col, end_line, end_col] (multi-line).
    """
    if len(r) >= 4:
        return r[2]
    if len(r) >= 3:
        return r[0]
    return -1


def load_index(scip_path: str) -> scip_pb2.Index:
    """Load and parse a SCIP protobuf index file."""
    with open(scip_path, "rb") as f:
        idx = scip_pb2.Index()
        idx.ParseFromString(f.read())
    return idx


def symbol_to_kind(sym: str) -> str:
    """Return a human-friendly kind for a C/C++ SCIP symbol string.

    scip-clang symbol descriptors (after the ``$ `` prefix) use:
      - ``Name(hash).`` for functions/methods
      - ``Name#`` for classes/structs/enums/typedefs
      - ``Name.`` for variables/fields (no hash in parens)
      - ``Name/`` or backtick-quoted ``\\`<file>/...\\`/`` for namespaces/files

    Examples:
        "cxx . . $ Graph#"                          -> "class"
        "cxx . . $ Graph#Node#"                     -> "class"
        "cxx . . $ Graph#hasNode(4a668f6de69bf818)." -> "function"
        "cxx . . $ Graph#Node#edges."               -> "variable"
        "cxx . . $ std/"                            -> "namespace"
        "cxx . . $ `<file>/graph.h`/"               -> "file"
    """
    if not sym or sym.startswith("local "):
        return "unknown"

    descriptors = sym.rsplit(' ', 1)[-1]  # Get the last part after the last space
    if not descriptors:
        return "unknown"

    # File-level namespace: `<file>/...`/
    if descriptors.startswith("`<file>/"):
        return "<file>"

    # Determine kind from the final descriptor suffix.
    # We need to find the last meaningful descriptor segment.
    # Remove backtick-quoted segments for analysis, then look at trailing chars.
    # The last char(s) determine the kind:
    #   - trailing "#"  → class/struct/enum
    #   - trailing ")." where there's a "(" before → function (hash signature)
    #   - trailing "."  (without preceding "(hash)") → variable
    #   - trailing "/"  → namespace

    if descriptors.endswith("/"):
        return "namespace"
    if descriptors.endswith("#"):
        return "class"

    # Check for function: ends with ")." and has "(hash" pattern
    # Pattern: name(hexhash).
    if descriptors.endswith("."):
        # Check if there's a (hash) before the final dot
        # Find the last segment (after the last # or the start)
        last_hash = descriptors.rfind("#")
        last_segment = descriptors[last_hash + 1:] if last_hash >= 0 else descriptors
        # Function pattern: name(hex_hash).
        if re.match(r'^[^(]+\([0-9a-f]+\)\.$', last_segment):
            return "function"
        return "variable"

    return "unknown"


# Regex to match the function hash pattern: name(hexhash).
_FUNC_HASH_RE = re.compile(r'^(.+?)\([0-9a-f]+\)\.$')

# Regex to strip backtick-quoted segments from a SCIP descriptor.
_BACKTICK_RE = re.compile(r'`[^`]*`')


def _namespace_parents(sym: str) -> List[str]:
    """Extract namespace ancestors from a scip-clang SCIP symbol string.

    Returns short_name versions of each namespace ancestor, innermost last.
    Used to build CONTAINS relationships from namespace/module nodes
    to classes and global variables defined within them.

    Examples:
        "cxx . . $ std/"                              -> []
        "cxx . . $ std/detail/"                       -> ["std"]
        "cxx . . $ std/detail/vector#"                -> ["std", "std.detail"]
        "cxx . . $ std/myVar."                        -> ["std"]
        "cxx . . $ `<file>/graph.h`/Graph#"           -> ["<file>/graph.h"]
        "cxx . . $ Graph#Node#"                       -> []
    """
    descriptors = sym.rsplit(' ', 1)[-1]
    if not descriptors:
        return []

    # File-level namespace: the `<file>/...`/ token itself is the module root.
    if descriptors.startswith("`<file>/"):
        # The file token is the outermost module; nothing encloses it.
        return []

    # Strip backtick-quoted segments so they don't confuse /-splitting.
    clean = _BACKTICK_RE.sub('', descriptors)

    # Split by '/' — namespace boundaries.  The last segment after the
    # final '/' contains the class/function/variable leaf; everything
    # before it is a namespace prefix.
    if '/' not in clean:
        return []

    ns_parts = clean.split('/')
    # Drop the leaf (last element); the remainder are namespace segments.
    ns_parts = [p for p in ns_parts[:-1] if p]

    if not ns_parts:
        return []

    # Build cumulative dotted prefixes: ["std", "std.detail", ...]
    parents: List[str] = []
    current: List[str] = []
    for part in ns_parts:
        current.append(part)
        parents.append('.'.join(current))
    return parents


def _is_global_variable(sym: str) -> bool:
    """Return True if *sym* is a namespace-/file-scope variable, not a class field.

    In scip-clang descriptors, ``#`` separates class levels.  A variable
    whose descriptor contains ``#`` is a class member; one without ``#``
    is a global (or namespace-scoped) variable.
    """
    descriptors = sym.rsplit(' ', 1)[-1]
    if not descriptors:
        return False
    # Ignore backtick-quoted segments (they may contain arbitrary chars).
    clean = _BACKTICK_RE.sub('', descriptors)
    return '#' not in clean


def short_name(sym: str) -> str:
    """Extract a dotted complete_name from a scip-clang SCIP symbol string.

    Returns only the complete_name as a dot-separated string.
    Strips signature hashes from function names.

    The descriptors portion (after ``$ ``) uses:
      - ``#`` to separate class/struct levels
      - ``(hash).`` suffix for functions
      - ``.`` suffix for variables/fields
      - ``/`` for namespaces

    Examples:
        "cxx . . $ Graph#Node#"                     -> "Graph.Node"
        "cxx . . $ Graph#Node#edges."               -> "Graph.Node.edges"
        "cxx . . $ Graph#hasNode(4a668f6de69bf818)." -> "Graph.hasNode"
        "cxx . . $ Graph#addNode(448e1223d74ef93)." -> "Graph.addNode"
        "cxx . . $ main(b126dc7c1de90089)."         -> "main"
        "cxx . . $ std/"                            -> "std"
        "cxx . . $ std/vector#"                     -> "std.vector"
        "cxx . . $ `<file>/graph.h`/"               -> "<file>/graph.h"
    """
    descriptors = sym.rsplit(' ', 1)[-1]  # Get the last part after the last space
    if not descriptors:
        return sym

    # File-level namespace: `<file>/path`/
    if descriptors.startswith("`<file>/"):
        # Extract the path between `<file>/ and `/
        inner = descriptors[len("`<file>/"):]
        if inner.endswith("`/"):
            inner = inner[:-2]
        return f"<file>/{inner}"

    # Split into segments by parsing the descriptor string.
    # Segments are separated by # (class boundary) and terminated by . or /
    parts: List[str] = []

    # Remove backticks
    descriptors = descriptors.replace('`', '')

    # Handle namespace prefix (segments ending with /)
    while "/" in descriptors:
        slash_idx = descriptors.index("/")
        ns_part = descriptors[:slash_idx]
        if ns_part:
            parts.append(ns_part)
        descriptors = descriptors[slash_idx + 1:]

    # Handle class segments (split by #)
    if "#" in descriptors:
        hash_segments = descriptors.split("#")
        for seg in hash_segments:
            if not seg:
                continue
            # Check if this is the last segment (function or variable)
            m = _FUNC_HASH_RE.match(seg)
            if m:
                parts.append(m.group(1))
            elif seg.endswith("."):
                parts.append(seg[:-1])
            else:
                parts.append(seg)
    else:
        # No class boundary — bare function or variable
        m = _FUNC_HASH_RE.match(descriptors)
        if m:
            parts.append(m.group(1))
        elif descriptors.endswith("."):
            parts.append(descriptors[:-1])
        elif descriptors.endswith("/"):
            parts.append(descriptors[:-1])
        elif descriptors:
            parts.append(descriptors)

    return ".".join(parts) if parts else sym


def find_scip_clang_binary() -> Optional[str]:
    """Locate the scip-clang binary.

    Resolution order:
      1. SCIP_CLANG_BIN environment variable
      2. Standard PATH lookup via shutil.which
      3. bash 'command -v' (honours shell PATH extensions like ~/.local/bin)
    """
    # 1. Explicit env var
    explicit = os.environ.get("SCIP_CLANG_BIN")
    if explicit:
        p = Path(explicit)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    # 2. Standard PATH
    found = shutil.which("scip-clang")
    if found:
        return found

    # 3. bash command -v fallback
    try:
        result = subprocess.run(
            ["bash", "-c", "command -v scip-clang"],
            capture_output=True, text=True, timeout=5,
        )
        bash_found = result.stdout.strip()
        if bash_found and Path(bash_found).is_file():
            return bash_found
    except Exception:
        pass

    return None


def run_scip_clang(repo_dir: str, command_json: str, output_path: str, timeout: int = 300) -> bool:
    """Run scip-clang on a repository and produce a SCIP index file.

    Args:
        repo_dir: Path to the C/C++ project root (should contain compile_commands.json).
        command_json: Path to the compile_commands.json file.
        output_path: Path where the .scip index file will be written.
        timeout: Maximum seconds to wait for indexing.

    Returns:
        True if indexing succeeded, False otherwise.
    """
    binary = find_scip_clang_binary()
    if not binary:
        print("Error: scip-clang binary not found. Please install scip-clang and ensure it's in your PATH or set SCIP_CLANG_BIN.")
        return False

    if not Path(command_json).is_file():
        print(f"Error: compile_commands.json not found at {command_json}")
        return False

    cmd = [binary,
           "--index-output-path", output_path,
           "--compdb-path", command_json]

    try:
        result = subprocess.run(
            cmd,
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if result.returncode == 0 and os.path.exists(output_path):
            return True
        print(f"scip-clang failed with return code {result.returncode}")
        print(f"stdout: {result.stdout}")
        print(f"stderr: {result.stderr}")
        return False
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False


def build_document_records(index: scip_pb2.Index, debug: bool = False) -> Dict[str, DocumentRecord]:
    """Return a dict mapping relative_path -> DocumentRecord from a SCIP index.

    Processes the SCIP index produced by scip-clang, extracting definitions
    (functions, classes, global variables, namespaces) and references (calls,
    inheritance, includes/imports) into DocumentRecord objects.

    Relationships emitted:
      * ``contains``  — class → nested class / method
      * ``contains``  — namespace → class / global variable
      * ``extends``   — class → base class
      * ``function_call`` — enclosing function → called function
      * ``imports``   — file → included file
    """
    records: Dict[str, DocumentRecord] = {}
    seen_symbols: Dict[str, Tuple[str, List[str], str]] = {}  # ident -> (kind, extends, file)
    pending_imports: Dict[str, set] = {}

    project_root = index.metadata.project_root
    if project_root.startswith("file://"):
        project_root = project_root[len("file://"):]

    # First pass: collect all symbol definitions and their metadata
    for doc in index.documents:
        for sym in doc.symbols:
            k = symbol_to_kind(sym.symbol)
            if k == "unknown":
                continue
            ident = short_name(sym.symbol)
            _extends: List[str] = []
            if k == "class" and sym.relationships:
                for rel in sym.relationships:
                    if rel.is_implementation:
                        _extends.append(short_name(rel.symbol))
            seen_symbols[ident] = (k, _extends, doc.relative_path)

    if debug:
        print(f"Indexed {len(seen_symbols)} symbols across {len(index.documents)} documents.")

    # Second pass: build document records with definitions and references
    for doc in index.documents:
        record = DocumentRecord(relative_path=doc.relative_path)
        with open(os.path.join(project_root, doc.relative_path), "r", encoding="utf-8", errors="ignore") as f:
            codes = f.read().splitlines()

        sorted_occs = sorted(
            doc.occurrences,
            key=lambda o: (
                o.range[0],
                -o.enclosing_range[2] if o.enclosing_range and len(o.enclosing_range) == 4
                else -o.range[2] if len(o.range) == 4 else -o.range[0]
            ),
        )

        pending_imports[doc.relative_path] = set()
        last_def: Optional[SymbolLocation] = None  # reset per document (O(1) function tracking)
        for occ in sorted_occs:
            if occ.symbol.startswith("local "):
                continue

            ident = short_name(occ.symbol)
            loc_type = symbol_to_kind(occ.symbol)
            start_line = occ.range[0] if occ.range else 0
            if occ.enclosing_range:
                end_line = _end_line_from_range(occ.enclosing_range)
            else:
                end_line = _end_line_from_range(occ.range)

            if occ.symbol_roles & ROLE_DEFINITION:
                # Determine the effective kind for this definition.
                # Global variables are variables not nested inside a class.
                if loc_type == "variable" and _is_global_variable(occ.symbol):
                    effective_kind = "variable"
                elif loc_type in ("class", "function", "namespace"):
                    effective_kind = loc_type
                else:
                    continue

                loc = SymbolLocation(
                    symbol=ident,
                    line=start_line,
                    end_line=end_line,
                    kind=effective_kind,
                    text="\n".join(codes[start_line:end_line + 1]) if start_line >=0 and end_line >= start_line else "",
                )
                record.definitions.append(loc)
                last_def = loc

                # --- CONTAINS: class → nested class / method -----------------
                # If ident has a dot and the immediate parent is a *class*
                # (not a namespace), add a contains edge.
                if "." in ident:
                    parent = ident.rsplit(".", 1)[0]
                    if parent and parent in seen_symbols:
                        parent_kind = seen_symbols[parent][0]
                        if parent_kind == "class":
                            record.references.append(
                                Relationship(
                                    source=parent,
                                    target=ident,
                                    kind="contains",
                                    line=start_line,
                                    end_line=end_line,
                                )
                            )

                # --- CONTAINS: namespace → class / global variable -----------
                # For class and global-variable definitions, walk up the
                # namespace hierarchy and emit a contains edge for every
                # namespace ancestor that exists in seen_symbols.
                if effective_kind in ("class", "variable"):
                    for ns_ident in _namespace_parents(occ.symbol):
                        if ns_ident in seen_symbols and seen_symbols[ns_ident][0] == "namespace":
                            record.references.append(
                                Relationship(
                                    source=ns_ident,
                                    target=ident,
                                    kind="contains",
                                    line=start_line,
                                    end_line=end_line,
                                )
                            )

                # Add EXTENDS relationships for inheritance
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
                                        end_line=end_line,
                                    )
                                )
            elif occ.symbol_roles & ROLE_IMPORT:
                # #include directives → file-level imports
                if ident in seen_symbols:
                    pending_imports[doc.relative_path].add(seen_symbols[ident][2])
            else:
                # Reference (function call, type usage, etc.)
                if loc_type == "function" and last_def and last_def.kind == "function":
                    record.references.append(
                        Relationship(
                            source=last_def.symbol,
                            target=ident,
                            kind="function_call",
                            line=start_line,
                            end_line=end_line,
                            text="\n".join(codes[start_line:end_line + 1]) if start_line >=0 and end_line >= start_line else "",
                        )
                    )

        records[doc.relative_path] = record

    # Emit file-level IMPORTS from collected #include references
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
                        end_line=0,
                        text="",
                    )
                )

    if debug:
        from collections import defaultdict as _defaultdict

        report_lines: List[str] = []

        def _p(line=""):
            report_lines.append(line)

        for rec in records.values():
            defs: Dict[str, list] = {}
            refs: Dict[str, list] = _defaultdict(list)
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

        out_path = "./scip_clang.out"
        with open(out_path, "w") as _f:
            _f.write("\n".join(report_lines) + "\n")
        print(f"Report written to {out_path}")

    return records
