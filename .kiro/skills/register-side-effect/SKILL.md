---
name: register-side-effect
description: Use when you need to analyze and document hardware register side effects for a Simics DML device model — specifically when asking "what happens when software writes/reads this register?" or generating a register behavior JSON for a device.
---

# Register Side-Effect Analyzer

Analyzes every active register in a Simics DML device model and produces a JSON file
documenting the simulated write/read side-effects — the functional transfer function
exposed to software through each register.

## Overview

**Background — Simics functional models and registers**

Simics is a full-system simulator that models hardware at the functional (transaction) level: the model must faithfully reproduce *what* a register does for software, not *how* the real silicon implements it internally.
Registers are the primary interface through which software controls and observes hardware:

- **Write** — software starts a hardware flow, changes device state, or triggers a
  capability (e.g., loading a counter, enabling an interrupt, issuing a command).
- **Read** — software samples device status, retrieves data, or acknowledges an event
  (e.g., reading a status register, getting a FIFO value, clearing a sticky bit).

In DML, these behaviors are implemented as callback methods on REGISTER and FIELD nodes:

| DML method | Triggered when |
|-----------|----------------|
| `after_write` / `write` / `write_register` / `write_action` | Software writes to the register |
| `after_read` / `read` / `read_register` / `read_action` | Software reads from the register |
| `set` | A register or field value is programmatically updated |
| `get` | A register or field value is sampled |

Templates (e.g., `read_only`, `write_1_clears`, `ignore_write`) provide reusable
default transfer functions inherited by registers and fields.

**This skill** traverses the Neo4j code graph to collect all DML methods and templates
for each active register, then uses the LLM to summarize the simulated hardware
behavior — the programmer's view — for both write and read operations.

Output: `<device-name>-reg.json` in the current working directory.

## Input

| Parameter | Required | Description |
|-----------|----------|-------------|
| `device-name` | yes | DML device name (e.g. `watchdog`, `sp_timer`) |
| `project-id` | yes | Potpie project UUID from `potpie-cli parse repo` |

## Output Schema

```json
[
  {
    "<bank_name>": [
      {
        "<register_name>": {
          "node_id": "<UUID of REGISTER node in code graph>",
          "write_effect": "<What hardware capability or state change the Simics model simulates when software writes to this register — the functional transfer function for writes>",
          "read_effect":  "<What data or status the Simics model returns, and any side effects triggered, when software reads from this register>",
          "keywords": ["<2-5 short hardware concept or signal names>"]
        }
      }
    ]
  },
  {
    "_summary": {
      "all_keywords": ["<sorted, deduplicated union of every keyword from all registers>"]
    }
  }
]
```

Only registers with at least one FUNCTION or TEMPLATE implementation are included
(active registers that model real hardware behavior).  Passive registers with no
callbacks — plain storage with no simulated side-effects — are omitted.

## Workflow

### SQL-based Register Task Tracking (Recommended for Large Devices)

For robust, scalable, and parallel processing of large register sets, use a SQL table to track register analysis tasks. This enables worker-style processing, atomic updates, and easy progress monitoring.

**Table schema:**

```sql
CREATE TABLE IF NOT EXISTS register_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  reg_name TEXT NOT NULL,
  bank_name TEXT NOT NULL,
  status TEXT DEFAULT 'pending',
  result_file TEXT,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_register_tasks_status ON register_tasks(status);
```

**Workflow:**
1. After Step 1 (extract/list), insert all registers as 'pending' into `register_tasks`.
2. Each worker/subagent fetches the next 'pending' register (with SQL `SELECT ... WHERE status='pending' LIMIT 1 FOR UPDATE`).
3. Worker processes the register, writes the result file, and updates status to 'done' (and sets `result_file`).
4. Progress and failures can be monitored and retried by querying the table.
5. Optionally, generate a human-readable reg_list.md with checkboxes for manual review.

This approach avoids race conditions, supports parallelism, and is robust for thousands of registers.

```dot
digraph register_side_effect {
    "File provided?" [shape=diamond];
    "list --file <path>" [shape=box];
    "extract --project-id ..." [shape=box];
    "--list-only?" [shape=diamond];
    "Print summary and stop" [shape=box];
    "Any active registers?" [shape=diamond];
    "For each register: needs_chunking?" [shape=diamond];
    "Single-chunk LLM call" [shape=box];
    "Parallel MAP: one task per chunk" [shape=box];
    "REDUCE: synthesize partial results" [shape=box];
    "Collect final {write_effect, read_effect}" [shape=box];
    "Write <device-name>-reg.json" [shape=box];
    "Report: no active registers found" [shape=box];

    "File provided?" -> "list --file <path>"        [label="yes"];
    "File provided?" -> "extract --project-id ..."  [label="no"];
    "list --file <path>"       -> "--list-only?";
    "extract --project-id ..." -> "--list-only?";
    "--list-only?" -> "Print summary and stop"  [label="yes"];
    "--list-only?" -> "Any active registers?"   [label="no"];
    "Any active registers?" -> "For each register: needs_chunking?" [label="yes"];
    "Any active registers?" -> "Report: no active registers found"  [label="no"];
    "For each register: needs_chunking?" -> "Single-chunk LLM call"           [label="false"];
    "For each register: needs_chunking?" -> "Parallel MAP: one task per chunk" [label="true"];
    "Single-chunk LLM call" -> "Collect final {write_effect, read_effect}";
    "Parallel MAP: one task per chunk" -> "REDUCE: synthesize partial results";
    "REDUCE: synthesize partial results" -> "Collect final {write_effect, read_effect}";
    "Collect final {write_effect, read_effect}" -> "For each register: needs_chunking?" [label="next register"];
    "Collect final {write_effect, read_effect}" -> "Write <device-name>-reg.json"        [label="all registers done"];
}
```

### Step 1 — Get bank/register list

**Check first: did the user provide an existing bank and register list JSON file?**

#### 1A — Existing file provided (skip Neo4j extraction)

If the user supplies a path to a previously generated `<device>-extract.json`, read it directly:

```bash
uv run python .kiro/skills/register-side-effect/scripts/extract_registers.py list \
    --file <device-name>-extract.json
```

This prints the same compact summary as `extract` without hitting Neo4j.

#### 1B — No file provided (run Neo4j extraction)

Traverse the code graph and write a new extracted file:

```bash
uv run python .kiro/skills/register-side-effect/scripts/extract_registers.py extract \
    --project-id <uuid> \
    --device-name <name> \
    [--output-file <path>]             \  # default: <device-name>-extract.json
    [--bank regs]                      \  # one or more bank names
    [--register WDOGLOAD WDOGVALUE]    \  # one or more register names
    [--list-only]                      \  # stop here: print summary, skip LLM analysis
    [--chunk-tokens 15000]             \
    [--max-called-by 10]                 \
    [--max-calls  10]
```

#### Step 1 output (both paths)

Both `list` and `extract` print the same compact summary:

```json
{
  "device": "watchdog",
  "project_id": "...",
  "output_file": "watchdog-extract.json",
  "list_only": false,
  "banks": [
    {"bank_name": "regs", "registers": ["WDOGLOAD", "WDOGVALUE", "WDOGCTRL"]}
  ]
}
```

**After Step 1, check `list_only`:**

```
summary.list_only == true  →  present the bank/register summary to the user and STOP.
                               Do NOT proceed to Step 2.
summary.list_only == false →  continue to Step 2.
```

Also stop if the user's original request contained phrases like "list only", "show registers", "what registers", or "just list" without asking for analysis.

---

The `get` step (used inside each subagent in Step 2) loads the file and prints the
full register entry for a single (bank, register) pair.  Use the dependency-free
`get_reg.py` — **not** `uv run` — so parallel subagents never contend on uv's lock:

```bash
python3 .kiro/skills/register-side-effect/scripts/get_reg.py \
    --file <device-name>-extract.json \
    --bank regs \
    --register WDOGLOAD
```

Item kinds in each chunk:

| kind | fields | description |
|------|--------|-------------|
| `template` | `name`, `field`, `description`, `source`, `called-by[]`, `calls[]` | DML source and docstring of a TEMPLATE node (from REGISTER or FIELD via IMPLEMENTS); `field` is empty for register-level templates, or the field name for field-level templates; called-by = functions that call any method defined in the template; calls = functions called by any method in the template |
| `function` | `name`, `description`, `function_source`, `field`, `called-by[]`, `calls[]` | A register-level (field="") or field-level (field=field name) FUNCTION with its docstring and call-graph context; each called-by/calls entry also carries `description` and `source` |

`get` output example:

```json
{
  "reg_name": "WDOGLOAD",
  "node_id": "abc-123",
  "total_estimated_tokens": 18000,
  "needs_chunking": true,
  "chunks": [
    {
      "chunk_id": 0,
      "total_chunks": 2,
      "estimated_tokens": 10000,
      "items": [
        {
          "kind": "template",
          "name": "read_only",
          "field": "",
          "description": "<docstring of the template node, or empty string>",
          "source": "<template DML source>",
          "called-by": [{"name": "some_init", "description": "...", "source": "..."}],
          "calls": [{"name": "signal_irq", "description": "...", "source": "..."}]
        },
        {
          "kind": "function",
          "name": "after_write",
          "field": "",
          "description": "<docstring of the function node, or empty string>",
          "function_source": "<register-level DML method>",
          "called-by": [{"name": "reload_counter", "description": "...", "source": "..."}],
          "calls": [{"name": "signal_irq",     "description": "...", "source": "..."}]
        },
        {
          "kind": "function",
          "name": "get",
          "field": "EN",
          "description": "<docstring of the function node, or empty string>",
          "function_source": "<field-level DML method>",
          "called-by": [],
          "calls": []
        }
      ]
    }
  ]
}
```

### Step 2 — Analyze side effects with LLM (map-reduce with parallel chunks)

**CRITICAL: Do NOT process registers one-at-a-time in this context window.**
Processing 75 registers sequentially will exhaust the context window after a few
registers, causing premature stops. Instead, dispatch registers in parallel batches
using subagents so the main context stays clean.

#### 2a — Dispatch all registers as parallel subagent tasks

Use the `task` tool to dispatch **all registers in one response** as parallel
`general-purpose` subagents — one subagent per register. Each subagent receives
the full self-contained prompt below and writes its result to a JSON file.

```
# Dispatch all N registers in a SINGLE response:
for reg_name in all_register_names:
    task(
        name=f"analyze-{bank_name}-{reg_name}",
        agent_type="general-purpose",
        mode="background",
        prompt=<subagent prompt — see below>
    )
# Then wait for ALL subagents to complete before Step 3.
```

**NEVER loop over registers one at a time in this context.** Always dispatch all
in one parallel batch. If the list is very large (>30 registers), split into
batches of 30 and dispatch each batch, waiting for each batch to finish before
dispatching the next.

**Subagent prompt template** (fill in per register):

```
You are a Simics DML device model analyst. Analyze one register and write the
result to a JSON file.

## Setup

Run this command to get the register's code items
(plain python3, no uv — safe for parallel execution):

  python3 .kiro/skills/register-side-effect/scripts/get_reg.py \
      --file <extract_json_file> \
      --bank <bank_name> \
      --register <reg_name>

Save the output as `reg_data`. Check `reg_data["needs_chunking"]`.

---
<PASTE THE FULL CONTENT OF STEPS 2b / 2c / 2d FROM SKILL.md HERE>
(copy the single-chunk prompt for needs_chunking=false,
 or the MAP+REDUCE prompts for needs_chunking=true)
---

## Output

Write the result as valid JSON to a file named:
  <output_dir>/<bank_name>__<reg_name>.json

File content (valid JSON, no markdown fences):
{
  "reg_name":    "<reg_name>",
  "bank_name":   "<bank_name>",
  "node_id":     "<reg_data.node_id>",
  "write_effect": "...",
  "read_effect":  "...",
  "keywords":     ["..."]
}
```

#### 2b — Single-chunk analysis prompt (needs_chunking = false)

*(Used inside each subagent when `reg_data["needs_chunking"] == false`)*

```
You are a Simics DML device model analyst.

CONTEXT
-------
Simics is a full-system functional simulator. Hardware is modeled at the transaction
level: what matters is faithfully reproducing the programmer's view — what software
observes when it reads or writes a hardware register — not the internal silicon
implementation.

REGISTER AND FIELD STRUCTURE
-----------------------------
In DML, a register is a named memory-mapped location that software accesses as a unit.
A register may be divided into named bit-fields (FIELD nodes), each representing a
logical sub-group of bits within the register (e.g., enable bits, mode selectors,
status flags). Fields allow fine-grained control and independent semantics over
different bit ranges of the same register word.

Software always reads/writes the register as a whole word. However, the DML model
may route the operation to field-level callbacks when specific bit-fields carry
independent hardware meaning. Therefore:
- Register-level callbacks (after_write, after_read, write_register, read_register,
  write_action, read_action) handle the full register access.
- Field-level callbacks (set, get, after_write, after_read) handle access to a
  specific bit-field within the register and implement that field's independent
  hardware behavior.
- Templates applied at the register level define default behavior for the whole
  register; templates applied to a field define default behavior for that field only.

DML callback methods that implement this behavior:
  after_write / write / write_register / write_action  → triggered on register write
  after_read  / read / read_register  / read_action   → triggered on register read
  set         → triggered when a field's value is assigned (field-level write)
  get         → triggered when a field's value is sampled (field-level read)

Templates are a DML code-reuse and inheritance mechanism: a register or field that
`is <template_name>` inherits all the template's methods as its default behavior.
Common templates: `read_only`, `write_1_clears`, `ignore_write`; device models also
define custom templates for shared logic across registers or fields.

TASK
----
Analyze register `<reg_name>` in bank `<bank_name>` of the Simics DML device `<device_name>`.
Below are the DML callback methods and templates for this register and its fields.
Items are labelled REGISTER-level or FIELD-level so you can reason about scope.

<for each item in chunks[0].items — render as follows:>

  If item.kind == "template":
    If item.field is empty:
      === REGISTER-LEVEL TEMPLATE (via IMPLEMENTS): <item.name> ===
      NOTE: This template defines the default write/read behavior for the whole
      register. Register-level or field-level methods shown below may override it.
    Else:
      === FIELD-LEVEL TEMPLATE [field: <item.field>] (via IMPLEMENTS): <item.name> ===
      NOTE: This template defines the default behavior for field `<item.field>` only.
      Other field-level or register-level methods may override it.
    <if item.description:> Description: <item.description>
    <item.source>

    --- Called-by (functions that invoke methods of <item.name>) ---
    <for each c in item["called-by"]:>
    [called-by] <c.name><if c.description: " — " + c.description>:
    <c.source>

    --- Calls (functions invoked by methods of <item.name>) ---
    <for each c in item.calls:>
    [calls] <c.name><if c.description: " — " + c.description>:
    <c.source>

  If item.kind == "function":
    If item.field is empty:
      === REGISTER-LEVEL FUNCTION: <item.name> ===
    Else:
      === FIELD-LEVEL FUNCTION [field: <item.field>]: <item.name> ===
    <if item.description:> Description: <item.description>
    <item.function_source>

    --- Called-by (functions that invoke <item.name>) ---
    <for each c in item["called-by"]:>
    [called-by] <c.name><if c.description: " — " + c.description>:
    <c.source>

    --- Calls (functions invoked by <item.name>) ---
    <for each c in item.calls:>
    [calls] <c.name><if c.description: " — " + c.description>:
    <c.source>

QUESTION
--------
From a software programmer's perspective:

1. write_effect — When software writes a value to `<reg_name>`, what hardware
   capability or state change does this Simics model simulate?
   - First describe any register-level write behavior (from REGISTER-LEVEL items).
   - Then, for each field that has its own write behavior, briefly describe what
     writing that field's bits causes (e.g., "Writing field FOO triggers...").
   - Finally, summarize the combined write side-effect at the
     register level (rolling up field effects into the overall register behavior).
   If no write callback is implemented at any level: "No write side-effect simulated
   (register stores the written value only)."

2. read_effect — When software reads `<reg_name>`, what data or status does the
   model return, and are there any side effects (e.g., clearing a sticky bit)?
   - First describe any register-level read behavior.
   - Then, for each field with independent read behavior, briefly describe it.
   - Summarize the combined read side-effect at the register level.
   If no read callback is implemented at any level: "No read side-effect simulated
   (register returns its stored value directly)."

3. keywords — List 2-5 short hardware concept or signal names (not function names
   or variable names from the code) that best characterize the hardware logic or
   capability this register is involved in. Think in terms of hardware architecture
   concepts: protocols, signals, power domains, state machines, bus interfaces, etc.
   Examples: ["Q-channel", "Q-active"], ["power-gating", "PKGC"], ["interrupt", "watchdog-reset"].

Reply with ONLY valid JSON, no markdown fences:
{"write_effect": "...", "read_effect": "...", "keywords": ["...", "..."]}
```

#### 2c — Multi-chunk analysis: parallel MAP phase (needs_chunking = true)

*(Used inside each subagent when `reg_data["needs_chunking"] == true`)*

Dispatch **all chunks as parallel tasks** (use the `task` tool, one call per chunk,
all in a single response):

```
You are a Simics DML device model analyst.

CONTEXT
-------
Simics models hardware functionally: registers are the software-hardware interface.
Writing to a register lets software trigger hardware capabilities or change device
state. Reading a register lets software sample hardware status or retrieve data.

REGISTER AND FIELD STRUCTURE
-----------------------------
A DML register may contain named FIELD nodes, each representing a bit-range with
independent hardware semantics. Register-level callbacks handle the full register
access; field-level callbacks (set/get/after_write/after_read on a field) handle
access to specific bit-fields. Templates at the register level set default behavior
for the whole register; templates at the field level set default behavior for that
field only. When synthesizing the register's behavior, field-level side-effects must
be rolled up into the overall register write/read description.

DML callbacks: after_write/write/write_register → register write; after_read/read/
read_register → register read; set → field write; get → field read.

Templates are a DML inheritance mechanism: a register or field that `is <template>`
inherits that template's methods as default behavior unless overridden. Assume the
register or field implements all functionalities defined in the template unless an
explicit override is shown.

TASK — PARTIAL ANALYSIS (chunk <chunk_id+1> of <total_chunks>)
------
You are seeing a PARTIAL view of register `<reg_name>` (bank `<bank_name>`,
device `<device_name>`). Only extract evidence visible in the code below —
do NOT speculate about code you have not seen.
Items are labelled REGISTER-level or FIELD-level so you can reason about scope.

<for each item in chunk.items — render as follows:>

  If item.kind == "template":
    If item.field is empty:
      === REGISTER-LEVEL TEMPLATE (via IMPLEMENTS): <item.name> ===
      NOTE: Defines default write/read behavior for the whole register.
      Register-level or field-level methods in this or other chunks may override it.
    Else:
      === FIELD-LEVEL TEMPLATE [field: <item.field>] (via IMPLEMENTS): <item.name> ===
      NOTE: Defines default behavior for field `<item.field>` only.
    <if item.description:> Description: <item.description>
    <item.source>

    --- Called-by (functions that invoke methods of <item.name>) ---
    <for each c in item["called-by"]:>
    [called-by] <c.name><if c.description: " — " + c.description>:
    <c.source>

    --- Calls (functions invoked by methods of <item.name>) ---
    <for each c in item.calls:>
    [calls] <c.name><if c.description: " — " + c.description>:
    <c.source>

  If item.kind == "function":
    If item.field is empty:
      === REGISTER-LEVEL FUNCTION: <item.name> ===
    Else:
      === FIELD-LEVEL FUNCTION [field: <item.field>]: <item.name> ===
    <if item.description:> Description: <item.description>
    <item.function_source>

    --- Called-by (functions that invoke <item.name>) ---
    <for each c in item["called-by"]:>
    [called-by] <c.name><if c.description: " — " + c.description>:
    <c.source>

    --- Calls (functions invoked by <item.name>) ---
    <for each c in item.calls:>
    [calls] <c.name><if c.description: " — " + c.description>:
    <c.source>

QUESTION
--------
Based ONLY on the code shown above, identify any evidence of:
- write_clues: callbacks or logic that execute when software WRITES the register or
  any of its fields. Note whether the clue is REGISTER-level or FIELD-level and which
  field if applicable (e.g., "FIELD FOO set(): triggers X"). Look for: after_write,
  write, set, field assignments, state changes, triggered flows.
- read_clues: callbacks or logic that execute when software READS the register or
  any of its fields. Note scope (REGISTER or FIELD level, and field name if applicable).
  Look for: after_read, read, get, return values, side-effects on read.
- keyword_clues: 2-5 hardware concept or signal names that this chunk's code
  relates to (hardware architecture terms, protocols, power states, signals —
  NOT code variable names or function names).

Reply with ONLY valid JSON, no markdown fences:
{
  "chunk_id": <chunk_id>,
  "write_clues": "<specific write callbacks or triggered behaviors observed, noting REGISTER/FIELD scope — or 'none seen in this chunk'>",
  "read_clues":  "<specific read callbacks or return-value logic observed, noting REGISTER/FIELD scope — or 'none seen in this chunk'>",
  "keyword_clues": ["..."]
}
```

All chunk tasks for one register can be dispatched in a **single response** as parallel calls.

#### 2d — Multi-chunk analysis: REDUCE phase (needs_chunking = true)

**Before sending the synthesis prompt, verify all chunks are accounted for:**

```
expected_chunk_ids = set(range(total_chunks))          # {0, 1, 2, ...}
returned_chunk_ids = {r["chunk_id"] for r in partial_results}
missing = expected_chunk_ids - returned_chunk_ids

if missing:
    # Re-dispatch only the missing chunks using the same MAP prompt from 2c
    # Wait for their results, then add them to partial_results
    # Do NOT proceed to REDUCE until missing is empty
    log: f"Chunks {sorted(missing)} did not return results — re-dispatching..."
    <re-run 2c MAP prompt for each chunk_id in missing>
    <collect results and extend partial_results>
    <repeat check until missing == set()>
```

Only when `len(partial_results) == total_chunks` proceed to the synthesis prompt below.

Once all chunk partial results are collected, send this synthesis prompt:

```
You are a Simics DML device model analyst.

CONTEXT
-------
Simics models hardware functionally: registers are the software-hardware interface.
Writing to a register lets software trigger hardware capabilities or change device
state. Reading a register lets software sample hardware status or retrieve data.

A DML register may contain named bit-fields with independent hardware semantics.
Field-level callbacks (set/get) implement per-field behavior; their side-effects
must be incorporated into the register-level write/read description.

You previously analyzed register `<reg_name>` (bank `<bank_name>`, device `<device_name>`)
in <total_chunks> separate code chunks and produced partial findings.

PARTIAL ANALYSES
----------------
<for each partial result:>
Chunk <chunk_id>:
  write_clues:   <partial.write_clues>
  read_clues:    <partial.read_clues>
  keyword_clues: <partial.keyword_clues>

TASK
----
Synthesize these partial findings into a complete, authoritative description of the
register's simulated behavior from the programmer's perspective.

Reply with ONLY valid JSON, no markdown fences:
{"write_effect": "...", "read_effect": "...", "keywords": ["...", "..."]}

Rules:
- write_effect: Combine all write_clues into one concise statement.
  * Start with register-level write behavior (if any).
  * Then mention each field with its own write behavior: "Writing field FOO causes..."
  * End with a side-effect description rolling up all field effects into the register's
    overall write side-effect from the programmer's perspective.
  If no write_clues in any chunk: "No write side-effect simulated (register stores the written value only)."
- read_effect: Combine all read_clues into one concise statement.
  * Start with register-level read behavior (if any).
  * Then mention each field with its own read behavior.
  * End with a side-effect description at the register level.
  If no read_clues in any chunk: "No read side-effect simulated (register returns its stored value directly)."
- keywords: Merge all keyword_clues across chunks and distill to 2-5 hardware
  concept or signal names that best characterize what hardware logic or capability
  this register is involved in. Use hardware architecture terms (protocols, signals,
  power states, bus interfaces), NOT code identifiers or function names.
- Be specific about field names, state variables, or signals affected.
- Do NOT repeat code; describe behavior in plain English as a programmer would understand it.
```

### Step 3 — Collect subagent results and write output

**First, verify all subagents completed successfully.**  Each subagent wrote a file
`<output_dir>/<bank_name>__<reg_name>.json`. Check that every register has a result
file; re-dispatch subagents for any that are missing or errored.

```
expected = {reg_name for reg_name in all_register_names}
completed = {f.stem.split("__")[1] for f in output_dir.glob(f"{bank_name}__*.json")}
missing   = expected - completed
if missing:
    # Re-dispatch subagents for missing registers (same subagent prompt)
    # Wait for them, then re-check until missing == set()
```

A register has **no side-effect** when both `write_effect` and `read_effect` contain
only the standard "no side-effect" fallback phrases (i.e. the model is pure storage).
Skip those registers from the output entirely.

Determine the two no-effect sentinel values:
```
NO_WRITE = "No write side-effect simulated (register stores the written value only)."
NO_READ  = "No read side-effect simulated (register returns its stored value directly)."
```

Group results by bank, skip no-effect registers, append a `_summary` section with
all unique keywords, write to `<device-name>-reg.json`, then display the keyword
set to the user:

```python
import json, pathlib

NO_WRITE = "No write side-effect simulated (register stores the written value only)."
NO_READ  = "No read side-effect simulated (register returns its stored value directly)."

# Load all per-register result files written by subagents
llm_result = {}
for f in output_dir.glob(f"{bank_name}__*.json"):
    r = json.loads(f.read_text())
    llm_result[r["reg_name"]] = r

all_keywords: set[str] = set()
output = []
for bank in banks:
    bank_registers = []
    for reg in bank["registers"]:
        r = llm_result.get(reg["reg_name"])
        if r is None:
            continue  # subagent result missing — already flagged above
        write_effect = r["write_effect"]
        read_effect  = r["read_effect"]

        # Skip registers with neither write nor read side-effect
        if write_effect == NO_WRITE and read_effect == NO_READ:
            continue

        kws = r.get("keywords", [])
        all_keywords.update(kws)
        bank_registers.append({
            reg["reg_name"]: {
                "node_id":      r["node_id"],
                "write_effect": write_effect,
                "read_effect":  read_effect,
                "keywords":     kws,
            }
        })
    if bank_registers:
        output.append({bank["bank_name"]: bank_registers})

# Append deduplicated summary at the bottom
output.append({"_summary": {"all_keywords": sorted(all_keywords)}})

out_path = pathlib.Path(f"{device_name}-reg.json")
out_path.write_text(json.dumps(output, indent=2))
```

After writing, show the user:

```
Output written to <device-name>-reg.json

Hardware concepts covered by this device's active registers:
  <sorted all_keywords, one per line, prefixed with •>
```

## Token Management

The script counts tokens using **tiktoken** (`cl100k_base` encoding, compatible with
GPT-4 and Claude BPE) when available, falling back to a `~4 chars/token` heuristic
otherwise.  `tiktoken>=0.12.0` is declared in the script's PEP 723 inline metadata,
so `uv run` installs it automatically.  Default chunk size is 15 000 tokens, which fits safely in a 64K-token model context with room
for system prompt and output.

| Model | Safe `--chunk-tokens` value |
|-------|-----------------------------|
| GPT-4o (64K limit) | 15 000 (default) |
| Claude Sonnet (200K limit) | 40 000 |
| GPT-4o-128K | 30 000 |

**Call-graph context is bounded** by `--max-called-by` and `--max-calls` (both
default 10).  The `function` item token cost includes the function's own source
plus all its called-by and calls functions, so a single function item with large
call-graph context may span a whole chunk.

Priority ordering ensures that high-signal content always appears in early chunks:
1. `template` — IMPLEMENTS templates
2. `function` — register-level functions first, then field-level functions, each with call-graph context

## Common Mistakes

| Mistake | Fix |
|---------|-----|
| No DEVICE node found | Verify `project-id` is correct and the repo has been parsed. Run `evaluation/get_project_id.py`. |
| Empty `banks` list | The device may use templates instead of inline BANKs; check EXTENDS edges. |
| No templates returned | Verify the graph has `IMPLEMENTS` edges; check with nl-cypher skill. |
| LLM returns markdown fences | Strip ` ```json ` / ` ``` ` before `json.loads()`. |
| `write_effect` says "No side-effect" for an obviously active register | Check DML method names — `after_write`, `write`, `write_register` all count. |
| Chunk partial results are inconsistent | The REDUCE prompt must include ALL partial results, not just the latest one. |
| `needs_chunking=true` but `chunks` has only 1 entry | Token estimate barely exceeded the limit; treat as single-chunk. |
