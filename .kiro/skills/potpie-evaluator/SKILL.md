---
name: potpie-evaluator
description: Evaluates potpie QnA agent response quality using pydantic_evals LLMJudge metrics (AnswerRelevancy, Faithfulness, ContextualRelevancy, ContextualPrecision, ContextualRecall, AgentBehaviorCompliance). Scores live agent responses against questions; optional golden answers unlock the retrieval-quality metrics; AgentBehaviorCompliance requires logfire tracing to be enabled.
homepage: https://github.com/intel-sandbox/potpie
requires:
  - potpie venv Python (`.venv/bin/python`)
---

# Potpie QnA Evaluator Skill

Evaluates the quality of potpie's QnA agent responses using `pydantic_evals` LLMJudge rubrics and deepeval-ported retrieval metrics. Sends live questions to the agent, collects answers and retrieval context, and scores them. No deepeval dependency.

## When to Use This Skill

- Measuring QnA agent response quality on a codebase project
- Regression testing after agent or model changes
- Benchmarking answer relevancy and retrieval quality across different projects
- Auditing whether the agent follows its workflow prompt (tool usage, todo tracking, structured formatting)

## Quick Start

```bash
cd potpie
source .env && .venv/bin/python .kiro/skills/potpie-evaluator/scripts/evaluate_qna.py \
  --cases evaluation/qna/qna_eval_dml_cases.yaml \
  --repo <repo-name> \
  --output evaluation/qna/score.md
```

Add `--debug-log` to capture the per-rubric LLM judge trace (for debugging metric results):

```bash
source .env && .venv/bin/python .kiro/skills/potpie-evaluator/scripts/evaluate_qna.py \
  --cases evaluation/qna/qna_eval_dml_cases.yaml \
  --repo <repo-name> \
  --output evaluation/qna/score.md \
  --debug-log /tmp/qna_eval.log
```

`AgentBehaviorCompliance` is enabled automatically when logfire tracing is active (no extra flag needed — see **Session Log File Paths** below).

The `--repo` flag auto-resolves the project ID from the project list by repo name. You can also pass `--project-id <id>` directly if you already have it.

## Prerequisites

- potpie `.venv` with all dependencies installed
- `.env` file with `CHAT_MODEL` set (e.g. `github_copilot/gpt-4o`)
- A parsed potpie project (visible in the project list)

## Evaluation Workflow

### Step 1: Prepare a Cases File

Create a YAML file with questions. Golden answers are optional — only the two retrieval-ranking metrics (`ContextualPrecision`, `ContextualRecall`) require them:

```yaml
cases:
  # Minimal — runs AnswerRelevancy, Faithfulness, ContextualRelevancy
  - question: "What is the overall architecture of this codebase?"

  # With golden answer — also runs ContextualPrecision and ContextualRecall
  - question: "What is the main entry point?"
    expected_output: "app/main.py bootstraps the FastAPI application."
```

### Step 2: Run Evaluation

```bash
cd potpie
source .env && .venv/bin/python .kiro/skills/potpie-evaluator/scripts/evaluate_qna.py \
  --cases evaluation/qna/<cases-file>.yaml \
  --repo <repo-name> \
  --output evaluation/qna/score.md
```

**Arguments:**

| Argument | Required | Default | Description |
|----------|----------|---------|-------------|
| `--cases` | yes | — | YAML file with questions (and optional `expected_output`) |
| `--repo` | yes* | — | Repo name to auto-resolve project ID |
| `--project-id` | yes* | — | Potpie project ID (alternative to `--repo`) |
| `--agent-id` | no | `codebase_qna_agent` | Agent to query |
| `--user-id` | no | `defaultuser` (or `POTPIE_USER_ID` env) | User ID owning the project |
| `--model` | no | `LITELLM_MODEL_NAME` or `CHAT_MODEL` env | LLM for scoring |
| `--output` | no | `score.md` | Output report path |
| `--debug-log` | no | _(disabled)_ | Append per-rubric LLM judge trace to FILE (for debugging; does not affect AgentBehaviorCompliance) |

*One of `--repo` or `--project-id` is required.

### Step 3: Read Results

The output markdown report contains:
- Overall score and per-metric averages
- Per-case breakdown with the agent's full answer, retrieved context chunks, and per-metric scores + reasons

**Passing threshold:** 50% per metric, 50% overall.

## Session Log File Paths

When `--debug-log FILE` is passed, three log files are written:

| File | Content |
|------|---------|
| `FILE` | Per-rubric LLM judge trace (rubric text, task output, score) |
| `FILE` with `.litellm` inserted before the extension | Raw LiteLLM `acompletion` requests + responses (messages, tools, finish_reason) |
| `FILE` with `.copilot` inserted before the extension | Raw Copilot SDK session requests + responses |

**Example** — `--debug-log /tmp/qna_eval.log` produces:
- `/tmp/qna_eval.log` — judge trace
- `/tmp/qna_eval.litellm.log` — LiteLLM session log
- `/tmp/qna_eval.copilot.log` — Copilot SDK session log

The `AgentBehaviorCompliance` metric reads the per-conversation OTEL JSONL trace written by logfire to `.traces/<agent_id>/<conversation_id>.jsonl` (one file per question) and reconstructs the full LLM session narrative via `_load_jsonl_session_for_case`. This happens automatically whenever logfire tracing is active — no `--debug-log` flag required.

### Logfire JSONL traces (when logfire tracing is enabled)

If `initialize_logfire_tracing()` is called (e.g. from `potpie_cli.py`) and no Logfire token is set, OTEL spans are written to:

```
.traces/<agent_id>/<conversation_id>.jsonl
```

For the QnA evaluator this means:

```
.traces/codebase_qna_agent/<uuid>.jsonl   # one file per question asked
```

Each file is newline-delimited JSON, one span per line, with fields:
`name`, `trace_id`, `span_id`, `parent_span_id`, `start_time`, `end_time`, `status`, `attributes`, `events`.

The `conversation_id` UUID is generated fresh for every question in `collect_answers` and is stamped onto the root OTEL span via `set_conversation_context`.

## Metrics

All metrics share a single judge model instance (configured once via `_build_judge_model`) and are executed through the same `Dataset.evaluate` / `LLMJudge` pipeline, so every scoring LLM call uses exactly the same model configuration.

### AnswerRelevancy
Measures whether the agent's answer is relevant to the question. Uses three LLMJudge rubrics (directness, absence of irrelevant content, specificity) and averages the pass rate. **Always computed.**

### Faithfulness
Measures whether every factual claim in the answer is grounded in the retrieved context chunks. Uses a single rubric. **Requires `retrieval_context`.**

### ContextualRelevancy *(ported from deepeval)*
Asks the LLM to extract statements from each retrieved context chunk and classify each as relevant (`yes`) or irrelevant (`no`) to the question. Score = `relevant_statements / total_statements`. **Requires `retrieval_context`.**

### ContextualPrecision *(ported from deepeval)*
Asks the LLM to classify each retrieved context node as useful (`yes`) or not (`no`) for producing the expected output, then computes a weighted MAP (Mean Average Precision) score. Relevant nodes ranked higher receive a better score. **Requires `retrieval_context` + `expected_output`.**

### ContextualRecall *(ported from deepeval)*
Asks the LLM to determine whether each sentence in the expected output can be attributed to at least one retrieved context node. Score = `attributed_sentences / total_sentences`. **Requires `retrieval_context` + `expected_output`.**

### AgentBehaviorCompliance *(new)*
Evaluates the raw LLM session log against the structured QnA workflow prompt (`qna_task_prompt` in `qna_agent.py`). Uses **5 rubrics**, each targeting one workflow stage:

| Rubric | Workflow Stage |
|--------|---------------|
| Question analysis | Step 1 — Identify question type, entities, scope, complexity |
| Code navigation tool usage | Step 2 — Used at least one graph/file tool before answering |
| Todo/requirements tracking | Step 2 — Tracked multi-step exploration with todo tools (or justified skipping) |
| Structured response formatting | Step 4 — Markdown headings, code blocks with language tags, file path citations |
| QA completeness check | Step 5 — Verified all aspects answered (get_requirements/read_todos or iterative refinement) |

Score = fraction of rubrics that pass (0–5 → 0%–100%). **Requires logfire tracing to be enabled** (so `.traces/<agent_id>/<conversation_id>.jsonl` files are written).

#### Context-window safety

The reconstructed session narrative is passed as `task_output` to the LLM judge for each of the 5 rubrics.  A complex QnA conversation can produce a JSONL trace of 200–500 KB (50–125 K tokens), which would overflow the judge model's context window (128 K tokens for `gpt-5-mini`).

When `len(session_log) > 80 000` characters (≈ 20 K tokens), `_compress_session_log` condenses the log to a budget-safe excerpt before scoring:

| Excerpt section | Content | Rubrics covered |
|-----------------|---------|-----------------|
| **First LLM turn** (verbatim, ≤ 20 K chars) | System instructions, tool list, initial question/planning exchange | 1 (question analysis), 2 (tool list present) |
| **Middle turns** (tool lines only) | `[TOOL CALL]`, `[TOOL RESULT]`, `[AVAILABLE TOOLS]` blocks; assistant prose elided | 2 (tool usage confirmed), 3 (todo/requirements calls) |
| **Last LLM turn** (verbatim, ≤ 20 K chars) | Final assistant message, any QA / completeness calls | 4 (formatting), 5 (QA completeness) |

The compressed excerpt is always ≤ 80 000 characters total.  No extra LLM calls are made — compression is purely string-based.  When compression fires, the evaluator prints:

```
[INFO] AgentBehaviorCompliance: session log compressed 245,312 → 80,000 chars (original exceeded 80,000-char budget)
```

## Scoring Thresholds

| Score | Status |
|-------|--------|
| ≥ 70% | Good |
| ≥ 50% | Pass |
| < 50% | Fail |

## Architecture

```
evaluate_qna.py                    # Entry point: loads questions, calls agent, runs scoring
  ├── collect_answers()            # Assigns UUID conversation_id per question, calls agent
  ├── _load_jsonl_session_for_case()  # Reads .traces/<agent_id>/<conv_id>.jsonl → narrative
  └── QnAEvaluator                 # Orchestrates all 6 metrics
        ├── _build_judge_model()          # Configures the shared judge model once
        └── Dataset.evaluate(...)         # pydantic_evals Dataset + LLMJudge pipeline
              ├── AnswerRelevancy, Faithfulness
              ├── ContextualRelevancy
              ├── ContextualPrecision
              ├── ContextualRecall
              ├── AgentBehaviorCompliance       # NEW — session log vs. workflow rubrics
              ├── _run_rubrics()                # pydantic_evals LLMJudge (all 6 metrics)
              │     └── _evaluate_dataset()     # Dataset.evaluate no-op task wrapper
              ├── _evaluate_dataset_per_case()  # Per-node booleans for MAP (ContextualPrecision)
              ├── _score_contextual_relevancy() # One Case per context chunk
              ├── _score_contextual_precision() # One Case per context node → MAP
              ├── _score_contextual_recall()    # One Case per expected-output sentence
              └── _score_behavior_compliance()  # 5 Cases — one per workflow stage rubric
```

## Debugging

Enable the per-rubric LLM judge trace to understand exactly what text each judge call sees and what verdict it returns:

```bash
source .env && .venv/bin/python .kiro/skills/potpie-evaluator/scripts/evaluate_qna.py \
  --cases evaluation/qna/qna_eval_dml_cases.yaml \
  --repo <repo-name> \
  --debug-log /tmp/qna_judge_trace.log
```

The log records for every rubric call:
- The full rubric text sent to the LLM judge
- The `task_output` (text the judge evaluates)
- The `inputs` dataclass (question/answer/context passed to the Case)
- The resulting average assertion score

This is the primary tool for diagnosing why `ContextualRecall` or `ContextualRelevancy` scores unexpectedly low.

## Troubleshooting

**Empty answers**
Check that the repo name resolves to a valid project and the project is fully parsed. Try `--project-id` directly if `--repo` lookup fails.

**`retrieval_context` is always 0 chunks**
Faithfulness, ContextualRelevancy, ContextualPrecision, and ContextualRecall will all be skipped; AnswerRelevancy still runs.

**ContextualPrecision / ContextualRecall scoring against agent answer instead of golden reference**
When no `expected_output` or `golden_answer` is present in the YAML, both metrics fall back to using the agent's own answer as the reference. The report reason field will say `[reference: agent answer]`. Add `expected_output` to the case for ground-truth comparison.

**AgentBehaviorCompliance skipped / scoring 0%**
This metric requires logfire tracing to be active so that `.traces/<agent_id>/<conversation_id>.jsonl` files are written during the agent run. Verify that `initialize_logfire_tracing()` is called (e.g. `LOGFIRE_TOKEN` is unset to trigger the file exporter) and that the `.traces/codebase_qna_agent/` directory contains non-empty `.jsonl` files after the run. If the JSONL files exist but the metric still scores 0%, check the debug trace log (via `--debug-log`) — the rubric text and session narrative excerpt are logged there, and the judge's reasoning will show why each rubric failed.

**AgentBehaviorCompliance LLM context-window error (400 / `context_length_exceeded`)**
This should not happen with the current code because `_compress_session_log` caps the session narrative at 80 000 characters (≈ 20 K tokens) before scoring.  If you see a 400 error anyway, it likely means the rubric text or other prompt overhead is unusually large.  Lower the `_MAX_LOG_CHARS` constant in `qna_evaluator.py` (e.g. to `40_000`) or switch to a model with a larger context window.

**Import errors**
Run using the potpie venv Python: `.venv/bin/python .kiro/skills/potpie-evaluator/scripts/evaluate_qna.py ...`
