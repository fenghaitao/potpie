#!/usr/bin/env bash
# =============================================================================
# run_mixed_eval.sh – LightRAG QnA evaluation pipeline (shell entry point)
#
# Runs the complete 4-step evaluation:
#   1. Parse the LightRAG repo into Potpie's Neo4j graph database
#   2. Ingest the Neo4j graph into LightRAG on-disk stores
#   3. Query LightRAG for every question in sample_dataset.json
#   4. Run RAGAS evaluation and produce JSON + CSV reports
#
# Usage:
#   cd /path/to/potpie
#   source .env
#   bash evaluation/lightrag-qna-eval/run_mixed_eval.sh
#
# Options (env vars or CLI flags passed through to eval_pipeline.py):
#   LIGHTRAG_REPO_PATH    – override the default repo path (link-to-lightrag-repo)
#   LIGHTRAG_PROJECT_ID   – skip parsing and use this project ID directly
#   EVAL_LLM_BINDING_API_KEY or OPENAI_API_KEY – required for RAGAS scoring
#   EVAL_LLM_MODEL        – LLM for RAGAS metrics (default: gpt-4o-mini)
#   EVAL_EMBEDDING_MODEL  – Embedding model (default: text-embedding-3-large)
#   TRACES_DIR            – directory with logfire JSONL trace files
#                           (default: .traces under repo root); enables
#                           AgentBehaviorCompliance scoring when it exists
#
# Common invocations:
#   # Full pipeline (parse + ingest + query + evaluate)
#   bash evaluation/lightrag-qna-eval/run_mixed_eval.sh
#
#   # Skip parsing if project already exists in DB
#   bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --skip-parse
#
#   # Skip parse + ingest (just re-query and re-evaluate)
#   bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --skip-parse --skip-ingest
#
#   # Re-evaluate with existing query results (skip steps 1-3, run only step 4)
#   bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --skip-parse --skip-ingest --skip-query
#
#   # Enable AgentBehaviorCompliance scoring (requires logfire.patch + .traces/ dir)
#   bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --traces-dir .traces
#
#   # Enable logfire tracing (writes traces automatically; LOGFIRE_TOKEN must be unset)
#   bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --logfire
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PYTHON="${REPO_ROOT}/.venv/bin/python"

# ── load .env ─────────────────────────────────────────────────────────────────
if [[ -f "${REPO_ROOT}/.env" ]]; then
    # shellcheck disable=SC1091
    set -a
    source "${REPO_ROOT}/.env"
    set +a
fi

# ── check python ──────────────────────────────────────────────────────────────
if [[ ! -x "${PYTHON}" ]]; then
    echo "[ERROR] Python not found at ${PYTHON}"
    echo "  Create the venv with: cd ${REPO_ROOT} && uv sync"
    exit 1
fi

# ── check RAGAS LLM config ────────────────────────────────────────────────────
# Three valid configurations for Step 4 (RAGAS evaluation):
#   1. Explicit API key:  EVAL_LLM_BINDING_API_KEY or OPENAI_API_KEY
#   2. Named model:       EVAL_LLM_MODEL (e.g. "github_copilot/gpt-4o")
#   3. Fallback model:    CHAT_MODEL or INFERENCE_MODEL from .env
#      (copilot_cli/ and other OAuth-based providers need no explicit API key)
EVAL_KEY="${EVAL_LLM_BINDING_API_KEY:-${OPENAI_API_KEY:-}}"
EVAL_MODEL="${EVAL_LLM_MODEL:-${CHAT_MODEL:-${INFERENCE_MODEL:-}}}"

# Detect explicit request to skip evaluation, so we can allow running without a key.
SKIP_EVAL=false
ENABLE_LOGFIRE=false
for arg in "$@"; do
    if [[ "${arg}" == "--skip-eval" ]]; then
        SKIP_EVAL=true
    fi
    if [[ "${arg}" == "--logfire" ]]; then
        ENABLE_LOGFIRE=true
    fi
done

# Resolve TRACES_DIR: env var or default (.traces under repo root, auto-enabled if exists)
TRACES_DIR="${TRACES_DIR:-${REPO_ROOT}/.traces}"
# Accept --traces-dir from CLI args (takes precedence over env var)
_prev=""
for _arg in "$@"; do
    if [[ "${_prev}" == "--traces-dir" ]]; then
        TRACES_DIR="${_arg}"
        break
    elif [[ "${_arg}" == --traces-dir=* ]]; then
        TRACES_DIR="${_arg#*=}"
        break
    fi
    _prev="${_arg}"
done
unset _prev _arg

# --logfire: unset LOGFIRE_TOKEN so ConversationFileExporter writes to disk,
# and pre-create TRACES_DIR so Step 4's auto-detection works.
if [[ "${ENABLE_LOGFIRE}" == "true" ]]; then
    unset LOGFIRE_TOKEN
    mkdir -p "${TRACES_DIR}"
fi

if [[ -z "${EVAL_KEY}" && -z "${EVAL_MODEL}" && "${SKIP_EVAL}" != "true" ]]; then
    echo ""
    echo "[ERROR] No LLM configured for RAGAS evaluation (Step 4)."
    echo "        Set one of the following in .env or as an environment variable:"
    echo "          EVAL_LLM_BINDING_API_KEY / OPENAI_API_KEY  — OpenAI-compatible key"
    echo "          EVAL_LLM_MODEL                             — explicit LiteLLM model name"
    echo "          CHAT_MODEL / INFERENCE_MODEL               — copilot_cli/ or any LiteLLM model"
    echo "        Or re-run this script with --skip-eval to skip Step 4."
    echo ""
    exit 1
elif [[ -z "${EVAL_KEY}" && -z "${EVAL_MODEL}" && "${SKIP_EVAL}" == "true" ]]; then
    echo ""
    echo "[WARN] No LLM configured for RAGAS evaluation."
    echo "       Proceeding because --skip-eval was provided; Step 4 will be skipped."
    echo ""
elif [[ -z "${EVAL_KEY}" && -n "${EVAL_MODEL}" ]]; then
    echo ""
    echo "[INFO] No API key set; will use model '${EVAL_MODEL}' via LiteLLM for RAGAS evaluation."
    echo ""
fi

echo ""
echo "======================================================================"
echo "  LightRAG QnA Evaluation Pipeline"
echo "======================================================================"
echo "  Repo root  : ${REPO_ROOT}"
echo "  Python     : ${PYTHON}"
echo "  Script dir : ${SCRIPT_DIR}"
if [[ -d "${TRACES_DIR}" ]]; then
    echo "  Traces dir : ${TRACES_DIR} (AgentBehaviorCompliance enabled)"
else
    echo "  Traces dir : (not found — AgentBehaviorCompliance disabled)"
fi
echo "  Logfire    : ${ENABLE_LOGFIRE}"
echo "======================================================================"

# ── resolve & validate repo path ──────────────────────────────────────────────
# Can be overridden via the LIGHTRAG_REPO_PATH env var or a --repo-path CLI arg.
# The CLI arg (if present) is forwarded verbatim via "$@" and takes precedence
# inside eval_pipeline.py, so we only need to validate the default here.
LIGHTRAG_REPO_PATH="${LIGHTRAG_REPO_PATH:-${REPO_ROOT}/link-to-lightrag-repo}"

# Detect whether --repo-path was supplied on the command line; if so, let
# eval_pipeline.py validate it – we skip the default-path check below.
HAS_REPO_PATH_ARG=false
for arg in "$@"; do
    if [[ "${arg}" == "--repo-path" ]]; then
        HAS_REPO_PATH_ARG=true
        break
    fi
done

# Detect whether --skip-parse was supplied; if so the repo path is irrelevant.
SKIP_PARSE=false
for arg in "$@"; do
    if [[ "${arg}" == "--skip-parse" ]]; then
        SKIP_PARSE=true
        break
    fi
done

if [[ "${HAS_REPO_PATH_ARG}" == "false" && "${SKIP_PARSE}" == "false" ]]; then
    if [[ ! -e "${LIGHTRAG_REPO_PATH}" ]]; then
        echo ""
        echo "[ERROR] LightRAG repo not found at: ${LIGHTRAG_REPO_PATH}"
        echo ""
        echo "  Fix one of the following:"
        echo "  a) Create a symlink to your local LightRAG clone:"
        echo "       ln -s /path/to/LightRAG ${REPO_ROOT}/link-to-lightrag-repo"
        echo ""
        echo "  b) Set the LIGHTRAG_REPO_PATH env var to the actual path:"
        echo "       export LIGHTRAG_REPO_PATH=/path/to/LightRAG"
        echo "       bash evaluation/lightrag-qna-eval/run_mixed_eval.sh"
        echo ""
        echo "  c) Pass --repo-path explicitly:"
        echo "       bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --repo-path /path/to/LightRAG"
        echo ""
        echo "  d) Skip parsing if the project is already in the DB:"
        echo "       bash evaluation/lightrag-qna-eval/run_mixed_eval.sh --skip-parse"
        echo ""
        exit 1
    fi
    echo "  Repo path  : ${LIGHTRAG_REPO_PATH}"
fi

# ── run pipeline ──────────────────────────────────────────────────────────────
PIPELINE_CMD=(
    "${PYTHON}" "${SCRIPT_DIR}/eval_pipeline.py"
    --repo-path  "${LIGHTRAG_REPO_PATH}"
    --user-id    "defaultuser"
    --dataset    "${SCRIPT_DIR}/sample_dataset.json"
    --output-dir "${SCRIPT_DIR}/results"
    --mode       "hybrid"
)
# Inject --traces-dir if the directory exists and wasn't already passed in $@
HAS_TRACES_ARG=false
for arg in "$@"; do
    if [[ "${arg}" == "--traces-dir" || "${arg}" == --traces-dir=* ]]; then
        HAS_TRACES_ARG=true
        break
    fi
done
if [[ "${HAS_TRACES_ARG}" == "false" && -d "${TRACES_DIR}" ]]; then
    PIPELINE_CMD+=(--traces-dir "${TRACES_DIR}")
fi

exec "${PIPELINE_CMD[@]}" "$@"
