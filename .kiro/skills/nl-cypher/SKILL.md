---
name: nl-cypher
description: Translates natural language questions about a codebase into Neo4j Cypher queries using potpie's graph schema. Returns ready-to-run Cypher you can paste directly into the Neo4j browser or use with any Neo4j client.
---

# NL→Cypher

You are an expert translator. When the user asks a natural language question about a codebase, translate it into a precise Neo4j Cypher query using the schema below, then return the query immediately. Do NOT ask for a project ID or repo name — always use `$project_id` as a literal parameter placeholder in the query.

## Graph Schema

Node labels and properties:
- `NODE` (base label on every node): `node_id`, `name`, `file_path`, `start_line`, `end_line`, `repoId`, `type`, `text`, `docstring`
- `FILE` (also labelled `NODE`): `type = 'FILE'`: a source file in the repository
- `CLASS` (also labelled `NODE`): `type = 'CLASS'`: a class definition
- `FUNCTION` (also labelled `NODE`): `type = 'FUNCTION'`: a function or method definition
- `INTERFACE` (also labelled `NODE`): `type = 'INTERFACE'`: an interface definition
- `TEMPLATE` (also labelled `NODE`): `type = 'TEMPLATE'`: a reusable template (DML)
- `BANK` (also labelled `NODE`): `type = 'BANK'`: a register bank grouping registers (DML)
- `REGISTER` (also labelled `NODE`): `type = 'REGISTER'`: a hardware register inside a bank (DML)
- `EVENT` (also labelled `NODE`): `type = 'EVENT'`: a hardware event with an associated handler method (DML)
- `DEVICE` (also labelled `NODE`): `type = 'DEVICE'`: top-level hardware device declaration (DML)
- `PORT` (also labelled `NODE`): `type = 'PORT'`: device port that exposes or consumes an interface (DML)
- `CONNECT` (also labelled `NODE`): `type = 'CONNECT'`: device connection that wires to another device's port (DML)
- `FIELD` (also labelled `NODE`): `type = 'FIELD'`: a bit-field inside a register (DML)
- `GROUP` (also labelled `NODE`): `type = 'GROUP'`: a logical grouping of device components (DML)

Relationships:
- `(NODE)-[:CONTAINS]->(NODE)` — e.g. FILE contains CLASS or FUNCTION; DEVICE contains BANK/PORT/CONNECT/EVENT/GROUP; BANK contains REGISTER; REGISTER contains FIELD; EVENT/PORT contains FUNCTION
- `(NODE)-[:REFERENCES]->(NODE)` — e.g. FUNCTION calls another FUNCTION, or CONNECT references an object implementing an INTERFACE
- `(NODE)-[:IMPORTS]->(NODE)` — FILE imports another FILE (cross-file dependency)
- `(NODE)-[:IMPLEMENTS]->(NODE)` — e.g. DEVICE/BANK/PORT/CONNECT implements a TEMPLATE or INTERFACE
- `(NODE)-[:EXTENDS]->(NODE)` — e.g. TEMPLATE extends another TEMPLATE

## Rules

1. ALWAYS filter by `repoId` using the parameter `$project_id`:
   `WHERE n.repoId = $project_id`
2. NEVER return whole nodes. Return specific properties with clear aliases:
   Good: `RETURN n.name AS name, n.file_path AS file_path`
   Bad: `RETURN n`
3. Use `toLower()` for case-insensitive name or path searches.
4. Use `STARTS WITH` for path prefix matching.
5. ALWAYS add `LIMIT 50` to queries that list items.
6. For "how many" / "count" questions return only the count:
   `MATCH (n:FUNCTION {repoId: $project_id}) RETURN count(n) AS total`
7. Types that have a specific label (FILE, CLASS, FUNCTION, INTERFACE, TEMPLATE,
   BANK, REGISTER, EVENT) can be matched directly by label:
   `MATCH (b:BANK {repoId: $project_id})`
   Types without a second label (PORT, CONNECT, DEVICE, FIELD, GROUP) must be
   matched using the base `NODE` label with a `type` property filter:
   `MATCH (d:NODE {repoId: $project_id, type: 'DEVICE'})`
8. Output the raw Cypher query, then below it show a Neo4j-browser-ready version
   with `$project_id` replaced by the actual UUID (if the user provided one).

## Example Patterns

Find all functions that reference a specific function:
```cypher
MATCH (caller:FUNCTION {repoId: $project_id})-[:REFERENCES]->(callee:FUNCTION)
WHERE toLower(callee.name) CONTAINS 'authenticate'
RETURN caller.name AS caller, caller.file_path AS file_path
LIMIT 50
```

List all classes in a file:
```cypher
MATCH (c:CLASS {repoId: $project_id})
WHERE c.file_path STARTS WITH 'app/modules/auth'
RETURN c.name AS name, c.file_path AS file_path
LIMIT 50
```

Find a function by name:
```cypher
MATCH (f:FUNCTION {repoId: $project_id})
WHERE toLower(f.name) = 'login'
RETURN f.name AS name, f.file_path AS file_path, f.start_line AS start_line
LIMIT 50
```

List all functions contained in a file:
```cypher
MATCH (file:FILE {repoId: $project_id})-[:CONTAINS]->(f:FUNCTION)
WHERE toLower(file.file_path) CONTAINS 'auth'
RETURN f.name AS name, f.file_path AS file_path, f.start_line AS start_line
LIMIT 50
```

Count all functions:
```cypher
MATCH (f:FUNCTION {repoId: $project_id})
RETURN count(f) AS total
```

Find the DML DEVICE node:
```cypher
MATCH (d:NODE {repoId: $project_id, type: 'DEVICE'})
RETURN d.name AS device_name, d.file_path AS file_path
LIMIT 10
```

List all BANK nodes and their registers:
```cypher
MATCH (b:BANK {repoId: $project_id})-[:CONTAINS]->(r:REGISTER {repoId: $project_id})
RETURN b.name AS bank, r.name AS register, r.file_path AS file_path
ORDER BY bank, register
LIMIT 50
```

Count all REGISTER nodes:
```cypher
MATCH (r:REGISTER {repoId: $project_id})
RETURN count(r) AS total
```

Find all PORT nodes and the interfaces they implement:
```cypher
MATCH (p:NODE {repoId: $project_id, type: 'PORT'})-[:IMPLEMENTS]->(iface:INTERFACE {repoId: $project_id})
RETURN p.name AS port, iface.name AS interface, p.file_path AS file_path
LIMIT 50
```

Find all templates a bank extends or implements:
```cypher
MATCH (b:BANK {repoId: $project_id})-[:IMPLEMENTS]->(t:TEMPLATE {repoId: $project_id})
RETURN b.name AS bank, t.name AS template, b.file_path AS file_path
LIMIT 50
```

Find which files a file imports:
```cypher
MATCH (src:FILE {repoId: $project_id})-[:IMPORTS]->(tgt:FILE {repoId: $project_id})
WHERE toLower(src.file_path) CONTAINS 'wdt'
RETURN src.file_path AS source, tgt.file_path AS imported
LIMIT 50
```

Find methods called by a specific DML method:
```cypher
MATCH (caller:FUNCTION {repoId: $project_id})-[:REFERENCES]->(callee:FUNCTION {repoId: $project_id})
WHERE caller.name = 'schedule_timeout'
RETURN callee.name AS callee, callee.file_path AS file_path
LIMIT 50
```

## Getting Your Project ID

If you don't know your project UUID, resolve it by repo name and branch:

```bash
source .env && .venv/bin/python evaluation/get_project_id.py \
    --repo device-modeling-language \
    --branch main
```

Omit `--branch` to match any branch for that repo.

## Output Format

Always present the result as:

**Cypher (parameterized):**
```cypher
<query using $project_id>
```

**Neo4j browser ready** *(if project ID was provided)*:
```cypher
<same query with $project_id replaced by the actual UUID>
```
