# 📊 LightRAG QnA Evaluation — RAGAS-based Quality Assessment

This folder contains a complete **4-step evaluation pipeline** that:

1. Parses the LightRAG repo into Potpie's **Neo4j knowledge graph**
2. Ingests the Neo4j graph into **LightRAG on-disk stores** (`ainsert_custom_kg`)
3. **Queries LightRAG** for every question in the dataset, capturing both answers and retrieved contexts
4. Runs **RAGAS evaluation** on the collected data and produces JSON + CSV reports

---

## 📁 Directory Structure

```
evaluation/lightrag-qna-eval/
├── run_mixed_eval.sh             ← Shell entry point (runs the whole pipeline)
├── eval_pipeline.py              ← Unified Python pipeline script (Steps 1–4)
├── query_and_build_dataset.py    ← Step 3: Query LightRAG, build eval dataset
├── evaluate_with_ragas.py        ← Step 4: Run RAGAS metrics
├── sample_dataset.json           ← 6 test questions about LightRAG with ground truths
├── README.md                     ← This file
└── results/                      ← Generated output (auto-created)
    ├── eval_dataset.json          ← Raw dataset with question/answer/context/ground_truth
    ├── ragas_results_<ts>.json    ← Full RAGAS evaluation results
    └── ragas_results_<ts>.csv     ← CSV export for spreadsheet analysis
```

---

## 🚀 Quick Start

### Prerequisites

```bash
cd /path/to/potpie

# Ensure venv is set up
uv sync

# Install evaluation dependencies (if not already done)
# Option A: OpenAI-compatible API (requires OPENAI_API_KEY or EVAL_LLM_BINDING_API_KEY)
uv pip install --python .venv/bin/python ragas datasets langchain-openai lightrag-hku

# Option B: LiteLLM / GitHub Copilot (no explicit API key needed)
#   Requires CHAT_MODEL or INFERENCE_MODEL set in .env (e.g. copilot_cli/gpt-4o)
uv pip install --python .venv/bin/python ragas datasets langchain-community lightrag-hku

# Set required env vars in .env:
#   Option A: OPENAI_API_KEY=<your-key>  (or EVAL_LLM_BINDING_API_KEY for custom endpoint)
#   Option B: CHAT_MODEL=copilot_cli/gpt-4o  (or any LiteLLM-supported model)
#   NEO4J_URI=bolt://localhost:7687
#   NEO4J_USERNAME=neo4j
#   NEO4J_PASSWORD=mysecretpassword
```

### Run the Full Pipeline

```bash
source .env
bash evaluation/lightrag-qna-eval/run_mixed_eval.sh
```

This will:
- Parse `link-to-lightrag-repo` into Neo4j (Step 1)
- Ingest into LightRAG local stores (Step 2)
- Query all 6 questions and build `results/eval_dataset.json` (Step 3)
- Run RAGAS and write `results/ragas_results_*.json` + `.csv` (Step 4)

### Skip Already-Done Steps

```bash
# Already parsed? Skip Step 1
bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --skip-parse

# Already parsed + ingested? Skip Steps 1 & 2
bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --skip-parse --skip-ingest

# Re-run evaluation on existing query results (no LightRAG call needed)
.venv/bin/python evaluation/lightrag-qna-eval/evaluate_with_ragas.py \
    --dataset evaluation/lightrag-qna-eval/results/eval_dataset.json
```

---

## ⚙️ Configuration

### LightRAG (query engine)

| Variable | Default | Description |
|---|---|---|
| `LIGHTRAG_WORKING_DIR` | `lightrag_storage` | On-disk storage root |
| `LIGHTRAG_EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | Sentence-transformers model |
| `LIGHTRAG_EMBEDDING_DIM` | `384` | Embedding dimension |
| `LIGHTRAG_QUERY_MODEL` | fallback to `CHAT_MODEL` | LiteLLM model for answer synthesis |
| `LIGHTRAG_QUERY_TEMPERATURE` | `0.3` | Generation temperature |
| `LIGHTRAG_PROJECT_ID` | _(none)_ | Default project ID (skips auto-resolve) |

### RAGAS (evaluation scoring)

Two backends are supported. The backend is selected automatically based on whether an API key is set.

**Option A — OpenAI-compatible** (requires `langchain-openai`):

| Variable | Default | Description |
|---|---|---|
| `EVAL_LLM_BINDING_API_KEY` | falls back to `OPENAI_API_KEY` | API key (required for this path) |
| `EVAL_LLM_MODEL` | `gpt-4o-mini` | LLM used to compute RAGAS metrics |
| `EVAL_LLM_BINDING_HOST` | _(none)_ | Custom OpenAI-compatible endpoint |
| `EVAL_EMBEDDING_MODEL` | `text-embedding-3-large` | Embedding model for Answer Relevancy |
| `EVAL_EMBEDDING_BINDING_API_KEY` | → `EVAL_LLM_BINDING_API_KEY` | API key for embeddings |
| `EVAL_EMBEDDING_BINDING_HOST` | → `EVAL_LLM_BINDING_HOST` | Endpoint for embeddings |
| `EVAL_LLM_MAX_RETRIES` | `5` | Retry failed LLM calls |
| `EVAL_LLM_TIMEOUT` | `180` | Request timeout (seconds) |

**Option B — LiteLLM / GitHub Copilot** (requires `langchain-community`; no explicit API key needed):

| Variable | Default | Description |
|---|---|---|
| `EVAL_LLM_MODEL` | → `CHAT_MODEL` → `INFERENCE_MODEL` | LiteLLM model name (e.g. `copilot_cli/gpt-4o`, `github_copilot/gpt-4o`) |
| `CHAT_MODEL` / `INFERENCE_MODEL` | _(from main `.env`)_ | Fallback model when `EVAL_LLM_MODEL` is unset |
| `EVAL_LLM_BINDING_HOST` | _(none)_ | Optional custom LiteLLM endpoint |
| `EVAL_EMBEDDING_MODEL` | → `LIGHTRAG_EMBEDDING_MODEL` → `all-MiniLM-L6-v2` | Local sentence-transformers model for embeddings |

---

## 📊 RAGAS Metrics

All four core RAGAS metrics are computed, matching the upstream LightRAG evaluation framework.  An optional fifth metric, **AgentBehaviorCompliance**, can be enabled when logfire JSONL traces are available (see below).

| Metric | What it measures | Target | Required |
|---|---|---|---|
| **Faithfulness** | Are answers grounded in retrieved context? Detects hallucinations. | ≥ 0.80 | always |
| **Answer Relevancy** | Does the answer address the question? | ≥ 0.80 | always |
| **Context Recall** | Was all relevant information retrieved? | ≥ 0.80 | always |
| **Context Precision** | Are retrieved passages clean (low noise)? | ≥ 0.80 | always |
| **RAGAS Score** | Average of the four metrics above | ≥ 0.80 | — |
| **AgentBehaviorCompliance** | Did the agent follow its QnA workflow? (question analysis, code-navigation tool usage, todo tracking, structured formatting, QA completeness) | ≥ 0.80 | opt-in |

> **AgentBehaviorCompliance** is opt-in and **separate** from the RAGAS Score.  It requires logfire JSONL trace files (written by the `ConversationFileExporter` from `logfire.patch`) and a `conversation_id` field on each dataset record.  Enable it by passing `--traces-dir .traces` to `evaluate_with_ragas.py`.  The 5 rubrics are fully self-contained — they embed all QnA workflow criteria inline, so no agent prompt file is needed. Each rubric is scored by the same `pydantic_evals` LLMJudge pipeline used by the `potpie-evaluator` skill.

### Score Interpretation

| Range | Status |
|---|---|
| 0.80 – 1.00 | ✅ Excellent – production-ready |
| 0.60 – 0.80 | ⚠️ Good – room for improvement |
| 0.40 – 0.60 | ❌ Poor – needs optimization |
| 0.00 – 0.40 | 🔴 Critical – major issues |

---

## 🧩 How It Integrates with the LightRAG Patch

The patch (`lightrag.patch`) added:

- `LightRAGIngestService` – exports Neo4j `NODE` rows (with docstrings) and relationships to LightRAG `ainsert_custom_kg`
- `LightRAGQueryService` – loads the on-disk workspace and runs `aquery` via LiteLLM
- `custom_kg_builder.py` – converts Neo4j rows to the LightRAG `custom_kg` schema

This evaluation flow sits on top of those services:

```
Neo4j (Potpie graph)
    └─ LightRAGIngestService.ingest_project()
           └─ LightRAG on-disk stores (JsonKV + NanoVectorDB + NetworkX)
                  └─ LightRAGQueryService.query()
                         └─ answer + contexts
                                └─ RAGAS evaluation
                                       └─ results/ragas_results_*.json
```

---

## 🗂️ Dataset Format

`sample_dataset.json` follows the same schema as the upstream LightRAG evaluation:

```json
{
  "test_cases": [
    {
      "question": "How does LightRAG solve the hallucination problem?",
      "ground_truth": "LightRAG solves the hallucination problem by ...",
      "project": "lightrag_evaluation_sample"
    }
  ]
}
```

The intermediate `results/eval_dataset.json` produced by Step 3 adds:

```json
{
  "meta": { "project_id": "...", "user_id": "...", "mode": "hybrid", ... },
  "records": [
    {
      "question": "...",
      "answer": "...",               ← from LightRAG aquery
      "ground_truth": "...",
      "retrieved_contexts": ["..."], ← from LightRAG context-only query
      "project": "...",
      "query_time_s": 4.2
    }
  ]
}
```

---

## 🛠️ Running Individual Steps

```bash
# Step 1 only – parse repo
.venv/bin/python potpie_cli.py parse repo link-to-lightrag-repo --no-lightrag

# Step 2 only – ingest (replace <project-id> with your ID)
.venv/bin/python potpie_cli.py lightrag ingest --project <project-id>

# Step 3 only – build query dataset
.venv/bin/python evaluation/lightrag-qna-eval/query_and_build_dataset.py \
    --project-id <project-id> \
    --user-id defaultuser \
    --mode hybrid

# Step 4 only – run RAGAS on existing dataset
.venv/bin/python evaluation/lightrag-qna-eval/evaluate_with_ragas.py \
    --dataset evaluation/lightrag-qna-eval/results/eval_dataset.json

# Step 4 with AgentBehaviorCompliance scoring enabled
# (requires logfire.patch applied + .traces/ dir written by ConversationFileExporter)
.venv/bin/python evaluation/lightrag-qna-eval/evaluate_with_ragas.py \
    --dataset evaluation/lightrag-qna-eval/results/eval_dataset.json \
    --traces-dir .traces
```

---

## 🐛 Troubleshooting

| Problem | Solution |
|---|---|
| `No module named 'ragas'` | `uv pip install --python .venv/bin/python ragas datasets langchain-openai` |
| `No module named 'lightrag'` | `uv pip install --python .venv/bin/python lightrag-hku` |
| `EVAL_LLM_BINDING_API_KEY or OPENAI_API_KEY is required` | Set `OPENAI_API_KEY` in `.env` |
| `Cannot determine project ID` | Pass `--project-id <id>` or set `LIGHTRAG_PROJECT_ID` in `.env` |
| `LightRAG ingest skipped: no_docstring_nodes` | Run inference step first (`parse repo` without `--no-lightrag`) |
| Context Precision shows NaN | Normal with small context sets; RAGAS needs ≥1 retrieved context |
| `LM returned 1 generations instead of 3` | Rate limit issue; set `EVAL_LLM_MAX_RETRIES=10` |
| `AgentBehaviorCompliance` skipped for all records | Pass `--traces-dir .traces` and ensure `logfire.patch` is applied so `.traces/<agent_id>/<conv_id>.jsonl` files are written during the query step |
| `AgentBehaviorCompliance` skipped for some records | Those records are missing a `conversation_id` field — re-run the query step with logfire tracing active (unset `LOGFIRE_TOKEN` to trigger the file exporter) |
| `pydantic_evals not available` | `uv pip install --python .venv/bin/python pydantic-evals` |
