---
name: lightrag-apps
description: Index any code repository into a LightRAG knowledge graph and query it with natural language. Supports hybrid, global, and local query modes.
homepage: https://github.com/intel-sandbox/potpie
metadata: {"clawdbot":{"emoji":"📚","requires":{"bins":["uv"]}}}
---

# LightRAG Spec Indexing & Querying (`pydantic-deep spec`)

Index specification documents into a LightRAG knowledge graph and query them with natural language using the `pydantic-deep spec` command.

## Quick Start

```bash
# Register a project and index spec files
pydantic-deep spec index --path /path/to/docs --project-name my-spec --local

# Query the indexed spec
pydantic-deep spec query "Tell me about X" --project-id <id> --local
```

## Commands

### `spec index` — Index documents

Reads all readable files under each `--path` (optionally filtered by `--ext`) and inserts their text into the project's LightRAG workspace.

If `--project-name` is given and the project doesn't exist yet, it is registered automatically.

```bash
# Index a single file
pydantic-deep spec index \
  --path /path/to/DML_1.4_Specification.md \
  --project-name simics-kb \
  --local

# Index a directory, markdown files only
pydantic-deep spec index \
  --path /path/to/docs \
  --ext md \
  --project-name simics-kb \
  --local

# Index multiple paths
pydantic-deep spec index \
  --path /path/to/docs \
  --path /path/to/specs \
  --ext md --ext rst \
  --project-name simics-kb \
  --local

# Use an existing project by ID
pydantic-deep spec index \
  --path /path/to/docs \
  --project-id <project-id> \
  --local
```

**Options:**

| Flag | Short | Description | Default |
|------|-------|-------------|---------|
| `--path` | `-P` | File or directory to index (repeatable) | *(required)* |
| `--project-name` | `-n` | Project name — auto-registers if not found | — |
| `--project-id` | `-p` | Existing project ID | — |
| `--ext` | `-e` | Extension filter, e.g. `--ext md` (repeatable) | all files |
| `--user-id` | | LightRAG workspace user ID | `defaultuser` |
| `--local` | | Use in-process PotpieRuntime (required for LightRAG) | `false` |

### `spec query` — Query the knowledge graph

```bash
# Basic query
pydantic-deep spec query "What is DML?" \
  --project-id <project-id> \
  --local

# Choose query mode
pydantic-deep spec query "Explain the reset sequence" \
  --project-id <project-id> \
  --mode local \
  --local
```

**Options:**

| Flag | Short | Description | Default |
|------|-------|-------------|---------|
| `--project-id` | `-p` | Project ID to query *(required)* | — |
| `--mode` | `-m` | Query mode: `local`, `global`, `hybrid`, `mix`, `naive`, `bypass` | `hybrid` |
| `--user-id` | | LightRAG workspace user ID | `defaultuser` |
| `--local` | | Use in-process PotpieRuntime (required for LightRAG) | `false` |

## Query Modes

- **hybrid** *(default)* — Combines keyword and vector search; best general-purpose
- **local** — Focus on locally connected nodes around matched entities
- **global** — Search across the entire knowledge graph
- **mix** — Merges local and global results
- **naive** — Direct vector similarity only; no graph traversal
- **bypass** — Pass query directly to the LLM without graph retrieval

## Prerequisites

- `pydantic-deep` CLI installed (`pip install -e pydantic-deepagents/`)
- Potpie databases running (Neo4j, Postgres, Redis) — or use `--local` with environment variables set
- LLM configured via `LIGHTRAG_QUERY_MODEL` env var (e.g. `copilot_cli/gpt-4o`)
- Embedding model configured via `LIGHTRAG_EMBEDDING_MODEL` env var

## Environment Variables

```bash
export LIGHTRAG_WORKING_DIR="./lightrag_storage"   # where LightRAG stores graph files
export LIGHTRAG_QUERY_MODEL="copilot_cli/gpt-4o"  # LLM for entity extraction & querying
export LIGHTRAG_EMBEDDING_MODEL="text-embedding-3-small"
export LIGHTRAG_EMBEDDING_DIM=1536
export NEO4J_URI="bolt://localhost:7687"
export POSTGRES_SERVER="localhost"
```

## Output

After `spec index`, LightRAG graph files are written to:

```
$LIGHTRAG_WORKING_DIR/<user_id>__<project_id>/
  ├── kv_store_*.json          # chunk / entity / relation key-value stores
  ├── vdb_*.json               # vector DB files
  └── graph_chunk_entity_relation.graphml
```

The workspace key is printed after each successful index run:
```
Done. inserted=1 document(s)
Workspace: defaultuser__<project-id>
Set as default: pydantic-deep config set potpie_project_id <project-id>
```

