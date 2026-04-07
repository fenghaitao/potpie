# SCIP-DML Design: Code Graph Construction for `.dml` Files

## Overview

DML (Device Modeling Language) files are parsed using a **SCIP-based** (Source Code Intelligence Protocol) pipeline rather than tree-sitter.  The pipeline produces a typed, directed **code graph** (NetworkX `MultiDiGraph`) that captures the structural and behavioral relationships between DML symbols.

The two primary source files are:

| File | Role |
|------|------|
| `scip/scip_dml.py` | SCIP index generation and symbol extraction |
| `app/modules/parsing/graph_construction/parsing_repomap.py` | Graph construction orchestration; converts DML symbols into graph nodes and edges |

---

## Pipeline: End-to-End Flow

```
dlsconfig.json
     │
     ▼
_run_scip_indexing(".dml")          parsing_repomap.py
     │
     ├─ gen_scip()                  scip_dml.py
     │    ├─ prepare_dls_tools()  ← auto-build dfa/dls from submodule
     │    ├─ cmake (generate dml_compile_commands.json)
     │    └─ dfa --scip-output → <device>.scip
     │
     └─ build_nodes_and_relationship()    scip_dml.py
          ├─ Loop A (per doc): build symbol_infors_per_doc
          │    └─ SymbolInformation.kind → readable label + extends list
          ├─ Loop B (per doc): process occurrences
          │    ├─ ROLE_DEFINITION   → SymbolLocation + (parent) contains Relationship
          │    ├─ IMPORT_DEFINITION → deferred imports set
          │    └─ method ref        → function_call Relationship
          └─ Post-loop: emit structural edges
               ├─ device → bank  (contains)
               ├─ device → direct children (including port, connect, event, method) (contains)
               ├─ parent → child  (contains)
               ├─ symbol → template  (extends)
               └─ connect → interface  (implements)
               │
               ▼
          list[DocumentRecord]           one per .dml file
               │
               ▼
     _scip_tags_for_dml()           parsing_repomap.py
          ├─ definitions → Tag(kind="def")
          └─ references  → Tag(kind="ref")
               │
               ▼
     create_graph()                 parsing_repomap.py
          └─ NetworkX MultiDiGraph  (nodes + edges)
```

---

## Step 0 — Toolchain Setup (`prepare_dls_tools`)

Before running `gen_scip`, the helper `prepare_dls_tools()` ensures the Rust
release binaries `dfa` and `dls` are available.

**Location:** `_DLS_ROOT = <repo_root>/dml-language-server`
(hard-coded path to the `dml-language-server` git submodule, one directory
above `scip/scip_dml.py`).

**Algorithm:**

1. Verify `_DLS_ROOT/.git` or `_DLS_ROOT/Cargo.toml` is present.  If not, raise
   `RuntimeError` with an actionable message:
   ```
   git submodule update --init dml-language-server
   ```
2. If `_DLS_ROOT/target/release/dfa` or `.../dls` are missing, run:
   ```
   cargo build --release --manifest-path ./Cargo.toml
   ```
   inside `_DLS_ROOT`.
3. Set `os.environ["DLS_ROOT"] = str(_DLS_ROOT)` and return `_DLS_ROOT`.

The submodule URL is declared in `.gitmodules`:
```
[submodule "dml-language-server"]
    path = dml-language-server
    url  = https://github.com/intel/dml-language-server.git
```

---

## Step 1 — SCIP Index Generation (`gen_scip`)

**Inputs**

| Parameter | Description |
|-----------|-------------|
| `device` | Path to the top-level DML device file, relative to `platform` |
| `platform` | Platform sub-directory under the repo root |
| `root_path` | Absolute path to the repo root |
| `scip_output` | Optional; defaults to `<device_name>.scip` |

**Process**

1. Calls `prepare_dls_tools()` to obtain `dfa` and `dls` binary paths (builds from the submodule if necessary).
2. Ensures `bt/dml_compile_commands.json` exists (runs `cmake` to generate it if missing).
3. Extracts the device name from the `device <name>;` declaration in the top-level file.
4. Runs `dfa --compile-info ... --workspace ... --scip-output ...` to produce the binary SCIP index.

**Output:** A binary `.scip` file (protobuf) containing `Index → [Document]` where each `Document` holds `occurrences` and `symbols`.

---

## Step 2 — Symbol Extraction (`build_nodes_and_relationship`)

### Helper: `get_record_for_path`

```python
get_record_for_path(records: list[DocumentRecord], relative_path: str | None) -> DocumentRecord
```

Linear search through `records` for a matching `relative_path` (normalised to
forward slashes).  Creates and appends a new `DocumentRecord` if none is found.
Used when post-loop structural edges must land in a specific file's record.

### Internal Data Structures

#### `SymbolLocation` — a definition node

| Field | Type | Description |
|-------|------|-------------|
| `symbol` | `str` | Short descriptor (e.g. `my_dev.my_bank.my_reg`) |
| `kind` | `str` | Symbol kind (see **Node Types** below) |
| `parent` | `str \| None` | Short name of the enclosing symbol (for nested symbols) |
| `locations` | `list[tuple[str, int, int]]` | One entry per partial declaration: `(relative_path, start_line, end_line)` — 0-based |
| `extends` | `set[str]` | Short names of templates this symbol extends/implements |
| `code` | `list[str]` | Source text snippets, one per `locations` entry |

> `locations` is a list rather than a single `(line, end_line)` pair because
> register, field, and bank symbols may be declared across multiple documents
> (partial declarations).  Post-loop code always reads `defn.locations[-1]` for
> the canonical location and merges `defn.code` into a single joined string.

#### `Relationship` — a directed edge

| Field | Type | Description |
|-------|------|-------------|
| `kind` | `str` | Edge kind (see **Edge Types** below) |
| `caller` | `str` | Source symbol short name (or file path for `imports`) |
| `callee` | `str` | Target symbol short name (or file path for `imports`) |
| `line` | `int` | Line where the relationship originates (default `-1`) |
| `end_line` | `int` | End line of the enclosing occurrence (default `-1`) |

#### `DocumentRecord` — per-file container

| Field | Type | Description |
|-------|------|-------------|
| `relative_path` | `str` | File path relative to the repo root |
| `definitions` | `list[SymbolLocation]` | All symbol definitions in this file |
| `references` | `list[Relationship]` | All edges originating in this file (structural + call + import) |
| `imports` | `list[str]` | Reserved; not currently populated (imports stored in `references`) |

### SCIP Symbol Classification

SCIP `SymbolInformation.kind` integer values are mapped to readable labels:

| Proto enum value | Label | Notes |
|-----------------|-------|-------|
| 7 | `template` | DML template (analogue of a class) |
| 21 | `interface` | DML interface descriptor |
| 26 | `method` | DML method |
| 33 | `object` → specialised | Documentation string disambiguates to a composite object type |

**Composite object types** (resolved from documentation field):
`port`, `bank`, `register`, `field`, `group`, `connect`, `event`, `implement`, `device`

Any symbol whose kind cannot be resolved is classified `"unknown"` and **skipped**.
`method default` (a template's default method body) is also skipped (`"unknown"`).

### Two-Loop Occurrence Processing

#### Loop A — Per-Document Symbol Metadata

Before processing occurrences, a first pass over every document's
`doc.symbols` (`SymbolInformation` entries) builds `symbol_infors_per_doc`:

```
symbol_infors_per_doc[doc.relative_path][raw_symbol] = (kind, [extended_template_short_names])
```

This isolates per-document metadata so cross-document symbol information
cannot leak between files.

#### Loop B — Per-Document Occurrences

Occurrences are sorted by `(start_line, -enclosing_end_line)` (outermost
enclosing scope first) and classified by `symbol_roles` bitmask:

**`ROLE_DEFINITION` occurrences**

1. Look up the symbol in `symbol_infors` (from Loop A for this document).  Skip if absent.
2. Skip top-level template declarations whose descriptor ends with `.dml#` (DML 1.4 boilerplate).
3. Skip `method` definitions that are default method bodies inherited inside a `template` scope.
4. Handle `interface` occurrences: record them in `interfaces` dict (connect → interface mapping) and `continue` without creating a `SymbolLocation`.
5. Accumulate partial declarations for `bank`/`register`/`field` symbols into an existing `SymbolLocation` (`locations` and `code` lists) rather than creating duplicates.
6. Otherwise create a new `SymbolLocation`.  Set `parent` for `register`, `field`, `implement`, and `method` symbols with depth ≥ 2.

**`IMPORT_DEFINITION` occurrences**

Collect `(ipath, start_line, end_line)` tuples into a per-document `imports` set.
After all occurrences in the document are processed, emit one
`Relationship(kind="imports", caller=doc.relative_path, callee=ipath)` per
unique import and append to `rec.references`.

**Reference occurrences (method calls)**

For occurrences that are neither `ROLE_DEFINITION` nor `IMPORT_DEFINITION`:

1. Skip if the current document has no definitions yet, or if the symbol is not a method.
2. Check that the reference line falls within the `enclosing_range` of the **last**
   processed `method` definition.
3. Emit a `function_call` `Relationship` from the enclosing method to the callee
   (self-calls excluded).

### Post-Loop Structural Edges

After all documents have been processed, three categories of edges are emitted:

#### 1. Device → Bank CONTAINS

If a `device` definition was encountered, iterate `seen_registers` and add a
`contains` `Relationship(caller=device_name, callee=bank.symbol)` for every `bank`.
All partial `bank`/`register`/`field` code snippets are merged into a single string.

#### 2. Device → Direct Children CONTAINS

Walk `seen_definitions` for symbols whose kind is in
`{"port", "connect", "event", "method"}`, whose name starts with `<device_name>.`,
and which have **exactly one dot** (direct children, not nested).  Emit a
`contains` `Relationship` from the device to each such child.

#### 3. Parent → Child CONTAINS (bank/register/field chain)

For every `SymbolLocation` whose `parent` is also in `seen_definitions`, emit a
`contains` `Relationship(caller=parent, callee=symbol)`.

#### 4. Symbol → Template EXTENDS

For every `SymbolLocation` with a non-empty `extends` set, emit an `extends`
`Relationship(caller=symbol, callee=template)` for each template that also
exists in `seen_definitions`.

#### 5. Connect → Interface IMPLEMENTS

Using the `interfaces` dict collected in Loop B, emit an `implements`
`Relationship(caller=connect, callee=interface)` for every connect symbol that
has kind `"connect"` in `seen_definitions`.  If the interface itself is not
already defined, a synthetic `SymbolLocation` with kind `"interface"` and
`locations=[("", 0, 0)]` is appended to the device record.

---

## Step 3 — Tag Conversion (`_scip_tags_for_dml`)

`DocumentRecord` objects are converted to `Tag` namedtuples (the same format used by tree-sitter) so that the generic `create_graph` logic can process them uniformly.

```python
Tag = namedtuple("Tag", "rel_fname fname line end_line name ident kind type base text")
```

| Source | Tag fields set |
|--------|----------------|
| `SymbolLocation` (definition) | `kind="def"`, `name=defn.symbol`, `ident=defn.symbol`, `type=defn.kind`, `text=<source lines>` |
| `Relationship` (reference) | `kind="ref"`, `name=ref.caller`, `ident=ref.callee`, `type=ref.kind`, `text=""` |

The `type` field on definition tags drives the graph node type (see below).  The `type` field on reference tags drives the graph edge type.

---

## Step 4 — Graph Construction (`create_graph`)

### Node Types

| Node type (in graph) | Source `tag.type` | DML concept |
|---------------------|-------------------|-------------|
| `FILE` | implicit (one per file) | `.dml` source file |
| `DEVICE` | `device` | Top-level DML device declaration |
| `TEMPLATE` | `template` | DML template definition |
| `METHOD` → `FUNCTION` | `method` | DML method |
| `BANK` | `bank` | Register bank |
| `REGISTER` | `register` | Hardware register |
| `FIELD` | `field` | Register bit-field |
| `PORT` | `port` | I/O port |
| `CONNECT` | `connect` | Port connection |
| `GROUP` | `group` | Logical grouping |
| `EVENT` | `event` | Simulation event |
| `IMPLEMENT` | `implement` | Template mixin implementation block |

> **Node identity for DML:** Unlike Python files where nodes are keyed `"file:SymbolName"`, DML nodes use the symbol's **short descriptor** directly (e.g. `bank.my_bank.reg`) as the node name (controlled by `dml_scip = True` branch in `create_graph`).

**Node attributes** (all types):

| Attribute | Description |
|-----------|-------------|
| `file` | Relative path of the containing `.dml` file |
| `line` | 0-based start line |
| `end_line` | 0-based end line |
| `type` | Node type string (e.g. `"TEMPLATE"`) |
| `name` | Short symbol name |
| `text` | Source text of the definition body |

### Edge Types

| Edge type | `_REL_KIND_TO_EDGE_TYPE` mapping | Meaning |
|-----------|----------------------------------|---------|
| `CONTAINS` | `"contains"` → `"CONTAINS"` | Structural containment (file→symbol or parent-symbol→child-symbol) |
| `EXTENDS` | `"extends"` → `"EXTENDS"` | A symbol extends a template (template inheritance) |
| `EXTENDS` | `"implements"` → `"EXTENDS"` | A connect symbol implements an interface |
| `IMPORTS` | `"imports"` → `"IMPORTS"` | A file imports another file |
| `REFERENCES` | `"function_call"` → `"REFERENCES"` | A method calls another method |

> The mapping `_REL_KIND_TO_EDGE_TYPE` in `parsing_repomap.py` translates the internal `Relationship.kind` strings from `scip_dml` into the canonical graph edge type strings.

**Edge attributes**:

| Attribute | Description |
|-----------|-------------|
| `type` | Edge type string (e.g. `"CONTAINS"`) |
| `ident` | Symbol identifier for the relationship |
| `ref_line` | Line where the reference occurs (REFERENCES/IMPORTS) |
| `end_ref_line` | End line of the reference occurrence |

---

## Configuration

### `dlsconfig.json` (required at repo root)

Tells the DML SCIP indexer which devices to process:

```json
{
  "devices": [
    { "project": "srv-pm/", "device": "code/my-device/device.dml" }
  ]
}
```

Each entry triggers a separate `gen_scip` + `build_nodes_and_relationship` run.

### `.potpieallowed.json` (optional at repo root)

Controls which file types and directories are included in graph construction:

```json
{
  "language": ["*.dml"],
  "includes": ["srv-pm/code/my-device/"]
}
```

DML SCIP indexing is only triggered when `".dml"` is present in the `language` list.

---

## Caching

| Cache | Key | Invalidation |
|-------|-----|--------------|
| Python SCIP (`scip_docs`) | `(repo_dir, newest_.py_mtime)` | Any `.py` file modification |
| DML SCIP (`dml_docs`) | `_scip_dml_repo_dir == repo_dir` | Per `create_graph` call (no mtime check yet) |

---

## Example: Symbol Short-Name Format

SCIP DML symbols follow the pattern:
```
dml simics <version> <package> <descriptor-path>
```

`dml_short_name()` strips the scheme prefix and trailing kind suffixes (`#`, `().`, `.`):

| Raw SCIP symbol | Short name |
|----------------|-----------|
| `dml simics 6 my_pkg my_dev.my_bank.my_reg#` | `my_dev.my_bank.my_reg` |
| `dml simics 6 my_pkg my_dev.my_method().` | `my_dev.my_method` |

---

## Summary Diagram

```
.dml files
    │
    ▼
[prepare_dls_tools]  ←  dml-language-server submodule
    │  cargo build --release (if binaries missing)
    ▼
[gen_scip] ──── dfa (DLS toolchain) ──── <device>.scip
    │
    ▼
[build_nodes_and_relationship]
    │
    ├── SymbolLocation (definitions)
    │     kind: device | template | method | bank | register | field |
    │           port | connect | group | event | implement | interface
    │
    └── Relationship (edges)
          kind: contains | extends | implements | function_call | imports
    │
    ▼
[_scip_tags_for_dml]  →  Tag namedtuples
    │
    ▼
[create_graph]
    │
    ├── Nodes: FILE, DEVICE, TEMPLATE, FUNCTION, BANK, REGISTER,
    │          FIELD, PORT, CONNECT, GROUP, EVENT, IMPLEMENT
    │
    └── Edges: CONTAINS, EXTENDS, REFERENCES, IMPORTS
```
