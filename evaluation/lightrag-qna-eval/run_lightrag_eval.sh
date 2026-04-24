#!/usr/bin/env bash
# =============================================================================
# run_lightrag_eval.sh – lightrag-apps SKILL QnA evaluation pipeline
#
# Runs a 3-step evaluation using the lightrag-apps SKILL directly (no Potpie
# parsing/ingestion pipeline):
#
#   1. INDEX  – build the LightRAG knowledge graph from a repo:
#                 uv run spec-graph index --repo <repo-path> --working-dir <dir>
#   2. QUERY  – query the graph for every question in sample_dataset.json
#                 (via query_lightrag_skill.py)
#   3. EVAL   – run RAGAS evaluation on the results
#                 (via evaluate_with_ragas.py, reused unchanged)
#
# Usage:
#   cd /path/to/potpie
#   source .env
#   bash evaluation/lightrag-qna-eval/run_lightrag_eval.sh
#
# Required env var:
#   SKILL_REPO_PATH          – path to the repo to index
#                              (or use --repo-path CLI flag)
#
# Optional env vars:
#   SKILL_DIR                – path to the lightrag-apps skill dir
#                              (default: .kiro/skills/lightrag-apps)
#   SKILL_WORKING_DIR        – on-disk LightRAG graph directory
#                              (default: spec_graph_storage/ under repo root)
#   EVAL_LLM_BINDING_API_KEY or OPENAI_API_KEY – required for RAGAS scoring
#   EVAL_LLM_MODEL           – LLM for RAGAS metrics (default: gpt-4o-mini)
#   EVAL_EMBEDDING_MODEL     – Embedding model (default: text-embedding-3-large)
#   TRACES_DIR               – directory with logfire JSONL trace files
#                              (default: .traces under repo root); enables
#                              AgentBehaviorCompliance scoring in Step 3
#                              when the directory exists
#
# Skip flags:
#   --skip-index    Skip Step 1 (graph must already exist in SKILL_WORKING_DIR)
#   --skip-query    Skip Step 2 (reuse existing results/eval_dataset.json)
#   --skip-eval     Skip Step 3 (just index + query, no RAGAS scoring)
#
# Common invocations:
#   # Full pipeline (index + query + evaluate)
#   bash evaluation/lightrag-qna-eval/run_lightrag_eval.sh --repo-path /path/to/repo
#
#   # Skip indexing if the graph is already built
#   bash evaluation/lightrag-qna-eval/run_lightrag_eval.sh --skip-index
#
#   # Re-evaluate with existing query results (run only Step 3)
#   bash evaluation/lightrag-qna-eval/run_lightrag_eval.sh --skip-index --skip-query
#
#   # Use a non-default retrieval mode
#   bash evaluation/lightrag-qna-eval/run_lightrag_eval.sh --repo-path /path/to/repo --mode local
#
#   # Enable AgentBehaviorCompliance scoring (requires logfire.patch + .traces/ dir)
#   bash evaluation/lightrag-qna-eval/run_lightrag_eval.sh --repo-path /path/to/repo --traces-dir .traces
#
#   # Enable AgentBehaviorCompliance scoring via --logfire (writes traces automatically)
#   # LOGFIRE_TOKEN must be unset so spans are written to .traces/ instead of the cloud
#   bash evaluation/lightrag-qna-eval/run_lightrag_eval.sh --repo-path /path/to/repo --logfire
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

# ── check uv ──────────────────────────────────────────────────────────────────
if ! command -v uv &>/dev/null; then
    echo "[ERROR] 'uv' not found on PATH."
    echo "  Install it with: curl -LsSf https://astral.sh/uv/install.sh | sh"
    exit 1
fi

# ── parse CLI flags ───────────────────────────────────────────────────────────
SKIP_INDEX=false
SKIP_QUERY=false
SKIP_EVAL=false
REPO_PATH_ARG=""
MODE_ARG=""
TRACES_DIR_ARG=""
ENABLE_LOGFIRE=false
EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --skip-index)   SKIP_INDEX=true;  shift ;;
        --skip-query)   SKIP_QUERY=true;  shift ;;
        --skip-eval)    SKIP_EVAL=true;   shift ;;
        --repo-path)    REPO_PATH_ARG="$2"; shift 2 ;;
        --repo-path=*)  REPO_PATH_ARG="${1#*=}"; shift ;;
        --mode)         MODE_ARG="$2"; shift 2 ;;
        --mode=*)       MODE_ARG="${1#*=}"; shift ;;
        --traces-dir)   TRACES_DIR_ARG="$2"; shift 2 ;;
        --traces-dir=*) TRACES_DIR_ARG="${1#*=}"; shift ;;
        --logfire)      ENABLE_LOGFIRE=true; shift ;;
        *)              EXTRA_ARGS+=("$1"); shift ;;
    esac
done

# ── resolve paths ─────────────────────────────────────────────────────────────
SKILL_DIR="${SKILL_DIR:-${REPO_ROOT}/.kiro/skills/lightrag-apps}"
SKILL_WORKING_DIR="${SKILL_WORKING_DIR:-${REPO_ROOT}/spec_graph_storage}"
DATASET="${SCRIPT_DIR}/sample_dataset.json"
OUTPUT_DIR="${SCRIPT_DIR}/results"
EVAL_DATASET="${OUTPUT_DIR}/eval_dataset.json"
MODE="${MODE_ARG:-${SKILL_QUERY_MODE:-hybrid}}"
# --traces-dir: CLI arg > env var TRACES_DIR > default (.traces under repo root, only used if it exists)
TRACES_DIR="${TRACES_DIR_ARG:-${TRACES_DIR:-${REPO_ROOT}/.traces}}"

# --logfire: if enabled, unset LOGFIRE_TOKEN so ConversationFileExporter writes to disk
# instead of the cloud, and pre-create the traces directory so Step 3 auto-enables
# AgentBehaviorCompliance scoring without needing --traces-dir.
if [[ "${ENABLE_LOGFIRE}" == "true" ]]; then
    unset LOGFIRE_TOKEN
    mkdir -p "${TRACES_DIR}"
fi

# ── check RAGAS LLM config ────────────────────────────────────────────────────
EVAL_KEY="${EVAL_LLM_BINDING_API_KEY:-${OPENAI_API_KEY:-}}"
EVAL_MODEL="${EVAL_LLM_MODEL:-${CHAT_MODEL:-${INFERENCE_MODEL:-}}}"

if [[ -z "${EVAL_KEY}" && -z "${EVAL_MODEL}" && "${SKIP_EVAL}" != "true" ]]; then
    echo ""
    echo "[ERROR] No LLM configured for RAGAS evaluation (Step 3)."
    echo "        Set one of the following in .env or as an environment variable:"
    echo "          EVAL_LLM_BINDING_API_KEY / OPENAI_API_KEY  — OpenAI-compatible key"
    echo "          EVAL_LLM_MODEL                             — explicit LiteLLM model name"
    echo "          CHAT_MODEL / INFERENCE_MODEL               — copilot_cli/ or any LiteLLM model"
    echo "        Or re-run this script with --skip-eval to skip Step 3."
    echo ""
    exit 1
elif [[ -z "${EVAL_KEY}" && -z "${EVAL_MODEL}" && "${SKIP_EVAL}" == "true" ]]; then
    echo ""
    echo "[WARN] No LLM configured for RAGAS evaluation."
    echo "       Proceeding because --skip-eval was provided; Step 3 will be skipped."
    echo ""
elif [[ -z "${EVAL_KEY}" && -n "${EVAL_MODEL}" ]]; then
    echo ""
    echo "[INFO] No API key set; will use model '${EVAL_MODEL}' via LiteLLM for RAGAS evaluation."
    echo ""
fi

# ── check skill dir ───────────────────────────────────────────────────────────
if [[ ! -d "${SKILL_DIR}" ]]; then
    echo ""
    echo "[ERROR] lightrag-apps skill directory not found: ${SKILL_DIR}"
    echo "        Set SKILL_DIR env var or ensure .kiro/skills/lightrag-apps exists."
    echo ""
    exit 1
fi

# ── validate repo path (only when indexing) ───────────────────────────────────
if [[ "${SKIP_INDEX}" == "false" ]]; then
    # CLI arg takes precedence, then env var, then default
    TARGET_REPO="${REPO_PATH_ARG:-${SKILL_REPO_PATH:-${REPO_ROOT}/link-to-lightrag-repo}}"

    if [[ -z "${TARGET_REPO}" || ! -e "${TARGET_REPO}" ]]; then
        echo ""
        echo "[ERROR] Repo to index not found at: ${TARGET_REPO:-<not set>}"
        echo ""
        echo "  Fix one of the following:"
        echo "  a) Pass --repo-path explicitly:"
        echo "       bash ${BASH_SOURCE[0]} --repo-path /path/to/repo"
        echo ""
        echo "  b) Set SKILL_REPO_PATH env var:"
        echo "       export SKILL_REPO_PATH=/path/to/repo"
        echo "       bash ${BASH_SOURCE[0]}"
        echo ""
        echo "  c) Create a symlink to your local repo clone:"
        echo "       ln -s /path/to/repo ${REPO_ROOT}/link-to-lightrag-repo"
        echo ""
        echo "  d) Skip indexing if the graph is already built:"
        echo "       bash ${BASH_SOURCE[0]} --skip-index"
        echo ""
        exit 1
    fi
fi

# ── banner ────────────────────────────────────────────────────────────────────
echo ""
echo "======================================================================"
echo "  lightrag-apps SKILL QnA Evaluation Pipeline"
echo "======================================================================"
echo "  Repo root  : ${REPO_ROOT}"
echo "  Python     : ${PYTHON}"
echo "  Skill dir  : ${SKILL_DIR}"
echo "  Working dir: ${SKILL_WORKING_DIR}"
echo "  Mode       : ${MODE}"
echo "  Dataset    : ${DATASET}"
echo "  Output dir : ${OUTPUT_DIR}"
[[ "${SKIP_INDEX}" == "false" ]] && echo "  Repo path  : ${TARGET_REPO}"
echo "  Skip index : ${SKIP_INDEX}"
echo "  Skip query : ${SKIP_QUERY}"
echo "  Skip eval  : ${SKIP_EVAL}"
echo "  Logfire    : ${ENABLE_LOGFIRE}"
if [[ -d "${TRACES_DIR}" ]]; then
    echo "  Traces dir : ${TRACES_DIR} (AgentBehaviorCompliance enabled)"
else
    echo "  Traces dir : (not found — AgentBehaviorCompliance disabled)"
fi
echo "======================================================================"

mkdir -p "${OUTPUT_DIR}"

# ── STEP 1: INDEX ─────────────────────────────────────────────────────────────
if [[ "${SKIP_INDEX}" == "true" ]]; then
    echo ""
    echo "======================================================================"
    echo "  STEP 1 – INDEX (skipped)"
    echo "======================================================================"
    if [[ ! -d "${SKILL_WORKING_DIR}" ]]; then
        echo ""
        echo "[WARN] Working directory does not exist: ${SKILL_WORKING_DIR}"
        echo "       The graph may not be built.  Step 2 (query) will likely fail."
        echo ""
    fi
else
    echo ""
    echo "======================================================================"
    echo "  STEP 1 – INDEX repo into LightRAG graph"
    echo "======================================================================"
    echo "  $ uv run --directory ${SKILL_DIR} spec-graph index \\"
    echo "      --repo ${TARGET_REPO} \\"
    echo "      --working-dir ${SKILL_WORKING_DIR}"
    echo ""

    # ── patch lightrag-hku's llama_index_impl.py BEFORE indexing ─────────────
    # pipmaster tries `pip install --upgrade llama-index` at import time, which
    # fails in restricted environments.  llama-index-core is already installed,
    # so changing the check to llama-index-core makes it a no-op.
    # Must run before `uv run spec-graph index` because the import happens
    # during indexing, not after.
    _SKILL_PYTHON="${SKILL_DIR}/.venv/bin/python"
    _LLAMA_IMPL="$("${_SKILL_PYTHON}" -c 'import inspect; import lightrag.llm.llama_index_impl as m; print(inspect.getsourcefile(m) or m.__file__)' 2>/dev/null || true)"
    if [[ -n "${_LLAMA_IMPL}" && -f "${_LLAMA_IMPL}" ]]; then
        "${_SKILL_PYTHON}" - "${_LLAMA_IMPL}" <<'PY'
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
updated = (
    text.replace('pm.is_installed("llama-index")', 'pm.is_installed("llama-index-core")')
        .replace('pm.install("llama-index")', 'pm.install("llama-index-core")')
)
if updated != text:
    path.write_text(updated, encoding="utf-8")
PY
    fi

    uv run \
        --directory "${SKILL_DIR}" \
        spec-graph index \
        --repo "${TARGET_REPO}" \
        --working-dir "${SKILL_WORKING_DIR}"
    echo ""
    echo "  ✅ Index complete."
fi

# ── STEP 2: QUERY ─────────────────────────────────────────────────────────────
if [[ "${SKIP_QUERY}" == "true" ]]; then
    echo ""
    echo "======================================================================"
    echo "  STEP 2 – QUERY (skipped)"
    echo "======================================================================"
    if [[ ! -f "${EVAL_DATASET}" ]]; then
        echo ""
        echo "[WARN] eval_dataset.json not found at: ${EVAL_DATASET}"
        echo "       Step 3 (RAGAS evaluation) will fail unless --skip-eval is set."
        echo ""
    fi
else
    echo ""
    echo "======================================================================"
    echo "  STEP 2 – QUERY via lightrag-apps SKILL"
    echo "======================================================================"
    echo "  $ ${PYTHON} ${SCRIPT_DIR}/query_lightrag_skill.py \\"
    echo "      --skill-dir   ${SKILL_DIR} \\"
    echo "      --working-dir ${SKILL_WORKING_DIR} \\"
    echo "      --dataset     ${DATASET} \\"
    echo "      --output      ${EVAL_DATASET} \\"
    echo "      --mode        ${MODE}"
    [[ "${ENABLE_LOGFIRE}" == "true" ]] && echo "      --logfire"
    echo ""

    QUERY_CMD=(
        "${PYTHON}" "${SCRIPT_DIR}/query_lightrag_skill.py"
        --skill-dir   "${SKILL_DIR}"
        --working-dir "${SKILL_WORKING_DIR}"
        --dataset     "${DATASET}"
        --output      "${EVAL_DATASET}"
        --mode        "${MODE}"
    )
    [[ "${ENABLE_LOGFIRE}" == "true" ]] && QUERY_CMD+=(--logfire)

    "${QUERY_CMD[@]}"

    echo ""
    echo "  ✅ Dataset built → ${EVAL_DATASET}"
fi

# ── STEP 3: RAGAS EVALUATION ──────────────────────────────────────────────────
if [[ "${SKIP_EVAL}" == "true" ]]; then
    echo ""
    echo "======================================================================"
    echo "  STEP 3 – RAGAS EVALUATION (skipped)"
    echo "======================================================================"
else
    echo ""
    echo "======================================================================"
    echo "  STEP 3 – RAGAS EVALUATION"
    echo "======================================================================"
    RAGAS_CMD=(
        "${PYTHON}" "${SCRIPT_DIR}/evaluate_with_ragas.py"
        --dataset "${EVAL_DATASET}"
        --output  "${OUTPUT_DIR}"
    )
    if [[ -d "${TRACES_DIR}" ]]; then
        RAGAS_CMD+=(--traces-dir "${TRACES_DIR}")
    fi

    echo "  $ ${RAGAS_CMD[*]}"
    echo ""

    "${RAGAS_CMD[@]}"

    echo ""
    echo "  ✅ Evaluation complete. Results written to ${OUTPUT_DIR}/"
fi

# ── done ──────────────────────────────────────────────────────────────────────
echo ""
echo "======================================================================"
echo "  Pipeline finished."
echo "  Results: ${OUTPUT_DIR}/"
echo "======================================================================"
echo ""
