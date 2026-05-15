#!/usr/bin/env python3
"""
Potpie QnA Agent Evaluator

Calls the live potpie QnA agent directly (via PotpieRuntime), captures
answers + retrieval_context, then scores with six metrics:

  - AnswerRelevancy          (always; no golden reference needed)
  - Faithfulness             (grounded in retrieved context, when available)
  - ContextualRelevancy      (fraction of context statements relevant to the question,
                              when retrieval_context is available)
  - ContextualPrecision      (relevant nodes ranked above irrelevant ones, weighted MAP;
                              when retrieval_context is available; uses expected_output
                              or golden_answer as reference, falls back to agent answer)
  - ContextualRecall         (fraction of reference sentences attributable to context;
                              when retrieval_context is available; uses expected_output
                              or golden_answer as reference, falls back to agent answer)
  - AgentBehaviorCompliance  (checks whether the agent followed the QnA workflow prompt:
                              question analysis, code navigation tool usage, todo tracking,
                              structured formatting, QA completeness; requires logfire
                              tracing to be enabled so .traces/ JSONL files are written)

AnswerRelevancy and Faithfulness use pydantic_evals LLMJudge rubrics.
The three Contextual* metrics are ported from deepeval and use direct LLM calls
— no deepeval dependency, uses pydantic_evals + CopilotModel already in the venv.

AgentBehaviorCompliance reads the per-conversation OTEL JSONL trace written by
logfire to .traces/<agent_id>/<conversation_id>.jsonl and reconstructs the full
LLM session (system instructions, tool calls, assistant messages) from span
attributes (gen_ai.input.messages, gen_ai.output.messages, gen_ai.system_instructions).

Usage:
  source .env && .venv/bin/python .kiro/skills/potpie-evaluator/scripts/evaluate_qna.py \\
    --cases evaluation/qna/qna_eval_dml_cases.yaml \\
    --project-id <project_id> \\
    --output evaluation/qna/score.md

Copyright 2025 Intel Corporation
Licensed under the Apache License, Version 2.0
"""

import argparse
import asyncio
import os
import sys
import uuid
import yaml
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Repo root on sys.path so potpie app + scoring modules are importable
# ---------------------------------------------------------------------------
_SCRIPT_DIR = Path(__file__).parent.resolve()
_SCORING_PATH = _SCRIPT_DIR / "deepeval-scoring"
_REPO_ROOT = _SCRIPT_DIR.parents[3]  # <repo>/.kiro/skills/potpie-evaluator/scripts/

for _p in [str(_SCRIPT_DIR), str(_SCORING_PATH), str(_SCORING_PATH / "evaluators"),
           str(_REPO_ROOT), str(_REPO_ROOT / ".kiro" / "runtime")]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Load .env so POSTGRES_SERVER, REDIS_URL, CHAT_MODEL etc. are available
_ENV_FILE = _REPO_ROOT / ".env"
if _ENV_FILE.exists():
    try:
        from dotenv import load_dotenv
        load_dotenv(_ENV_FILE, override=False)
    except ImportError:
        pass

from session_ports import apply_session_ports  # .kiro/runtime/session_ports
apply_session_ports(_REPO_ROOT)


def load_questions(cases_file: str) -> list:
    path = Path(cases_file)
    if not path.exists():
        print(f"[FAIL] Cases file not found: {cases_file}")
        sys.exit(1)

    with open(path) as f:
        data = yaml.safe_load(f)

    cases = data.get("cases", data) if isinstance(data, dict) else data
    questions = []
    for case in cases:
        q = case.get("question") or case.get("input") or case.get("query", "")
        if q:
            entry = {"question": q}
            # Pass through golden reference if present — used by ContextualPrecision
            # and ContextualRecall (both keys are accepted by QnAEvaluator)
            for key in ("expected_output", "golden_answer"):
                if case.get(key):
                    entry[key] = case[key]
                    break
            questions.append(entry)
        else:
            print(f"[WARN] Skipping case with no question: {case}")

    print(f"[PASS] Loaded {len(questions)} questions from {cases_file}")
    return questions


async def resolve_project_id(repo_name: str, user_id: str) -> str:
    from potpie.runtime import PotpieRuntime
    runtime = PotpieRuntime.from_env()
    await runtime.initialize()
    try:
        projects = await runtime.projects.list(user_id=user_id)
        matches = [p for p in projects if p.repo_name == repo_name]
        if not matches:
            print(f"[FAIL] No project found with repo_name='{repo_name}'")
            sys.exit(1)
        return matches[0].id
    finally:
        await runtime.close()


async def collect_answers(questions: list, project_id: str, agent_id: str, user_id: str) -> list:
    from potpie.runtime import PotpieRuntime
    from app.modules.intelligence.agents.chat_agent import ChatContext
    # Initialize OTEL tracing in this subprocess so agent spans are written to
    # .traces/<agent_id>/<conversation_id>.jsonl for AgentBehaviorCompliance.
    try:
        from app.modules.intelligence.tracing.logfire_tracer import initialize_logfire_tracing
        initialize_logfire_tracing()
    except Exception as exc:
        print(f"[WARN] Could not initialize logfire tracing: {exc}")

    runtime = PotpieRuntime.from_env()
    await runtime.initialize()

    try:
        project_info = await runtime.projects.get(project_id)
        project_name = project_info.repo_name
    except Exception as exc:
        print(f"[WARN] Could not fetch project info: {exc}")
        project_name = project_id

    cases = []
    try:
        # Import TRACES_DIR so we can flush unknown traces after each question.
        from app.modules.intelligence.tracing.logfire_tracer import TRACES_DIR
        _unknown_jsonl = TRACES_DIR / "unknown" / "unknown.jsonl"

        for i, q_entry in enumerate(questions):
            question = q_entry["question"]
            # One UUID per question so the logfire trace and session-log slices
            # can be correlated to this specific ask.
            conversation_id = str(uuid.uuid4())
            # Clear any leftover unknown traces before the question so only this
            # question's spans accumulate in the file.
            if _unknown_jsonl.exists():
                _unknown_jsonl.unlink()
            print(f"  [{i+1}/{len(questions)}] Asking: {question[:80]}...")
            try:
                agent_handle = getattr(runtime.agents, agent_id)
                ctx = ChatContext(
                    project_id=project_id,
                    project_name=project_name,
                    curr_agent_id=agent_id,
                    query=f"[project_id:{project_id}] {question}",
                    history=[],
                    user_id=user_id,
                    conversation_id=conversation_id,
                )
                response = await agent_handle.query(ctx)
                answer = response.response or ""
                retrieval_context = response.retrieval_context or []
                print(f"    -> Got answer ({len(answer)} chars), {len(retrieval_context)} context chunks")
            except Exception as exc:
                print(f"    -> [WARN] Agent call failed: {exc}")
                answer = ""
                retrieval_context = []

            # Flush unknown traces → proper per-conversation file.
            # pydantic-ai model spans don't carry conversation_id so the
            # ConversationFileExporter writes them to unknown/unknown.jsonl.
            # Move those spans to <agent_id>/<conversation_id>.jsonl so
            # _load_jsonl_session_for_case can find them later.
            if _unknown_jsonl.exists() and _unknown_jsonl.stat().st_size > 0:
                dest_dir = TRACES_DIR / agent_id
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = dest_dir / f"{conversation_id}.jsonl"
                import shutil
                shutil.move(str(_unknown_jsonl), str(dest))

            case = {
                "question": question,
                "answer": answer,
                "retrieval_context": retrieval_context,
                # Store conversation_id so the session-log slicer can tag entries
                "_conversation_id": conversation_id,
            }
            # Carry over any golden reference so ContextualPrecision/Recall can use it
            for key in ("expected_output", "golden_answer"):
                if q_entry.get(key):
                    case[key] = q_entry[key]
                    break
            cases.append(case)
    finally:
        await runtime.close()

    return cases


def _extract_system_instructions_from_log(session_log: str) -> str:
    """Extract the [SYSTEM INSTRUCTIONS] content from the first LLM turn in a session log.

    The session narrative produced by _load_jsonl_session_for_case() contains blocks of
    the form::

        [SYSTEM INSTRUCTIONS]
        <full system prompt sent to the LLM>

    This function returns the first such block verbatim so it can be used as
    ``agent_instructions`` for AgentBehaviorCompliance.  The extracted text is the
    actual system message the agent received — role + goal + backstory + task prompt
    all combined — which is strictly more accurate than importing qna_task_prompt alone.

    Returns an empty string if no [SYSTEM INSTRUCTIONS] block is present.
    """
    import re as _re
    m = _re.search(
        r"\[SYSTEM INSTRUCTIONS\]\n(.*?)(?:\n\[(?:AVAILABLE TOOLS|USER|ASSISTANT|TOOL CALL|TOOL RESULT|LLM TURN)|\n={50,}|\Z)",
        session_log,
        _re.DOTALL,
    )
    return m.group(1).strip() if m else ""


def _load_skill_instructions(agent_id: str) -> str:
    """Find and return the SKILL.md content for the given agent_id.

    Scans ``.kiro/skills/*/SKILL.md`` relative to ``_REPO_ROOT`` and returns
    the content of the first SKILL.md whose directory name (normalized:
    lowercase, dashes→underscores) shares a leading word with the
    normalized agent_id (lowercase, ``_agent`` suffix stripped).

    The agent_id is passed via ``--agent-id`` on the command line (default:
    ``codebase_qna_agent``).  It comes from ``ctx.curr_agent_id`` which is
    set by the caller before invoking the agent — for example, a skill-backed
    agent would set ``curr_agent_id`` to a value whose leading word matches
    the skill directory name so the SKILL.md is automatically located here.

    Returns an empty string if no matching SKILL.md is found.
    """
    skills_dir = _REPO_ROOT / ".kiro" / "skills"
    if not skills_dir.is_dir():
        return ""

    # Normalise agent_id: lowercase, strip trailing _agent
    norm_id = agent_id.lower()
    if norm_id.endswith("_agent"):
        norm_id = norm_id[: -len("_agent")]
    # First word of the normalised agent_id (before the first underscore)
    id_prefix = norm_id.split("_")[0]

    for skill_dir in sorted(skills_dir.iterdir()):
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        # Normalise skill directory name: lowercase, dashes→underscores
        skill_slug = skill_dir.name.lower().replace("-", "_")
        # First word of the skill slug (before the first underscore)
        skill_prefix = skill_slug.split("_")[0]
        if id_prefix == skill_prefix:
            try:
                content = skill_md.read_text(encoding="utf-8", errors="replace")
                print(f"[INFO] Loaded agent instructions from {skill_md.relative_to(_REPO_ROOT)}")
                return content
            except Exception as exc:
                print(f"[WARN] Could not read {skill_md}: {exc}")
                return ""

    # Fallback: import the agent module and extract its task prompt + AgentConfig fields.
    # This covers built-in agents (e.g. codebase_qna_agent) that have no matching SKILL.md.
    _AGENT_MODULE_MAP = {
        "codebase_qna_agent": "app.modules.intelligence.agents.chat_agents.system_agents.qna_agent",
    }
    module_path = _AGENT_MODULE_MAP.get(agent_id)
    if module_path:
        try:
            import importlib
            mod = importlib.import_module(module_path)
            parts = []
            # Prepend role/goal/backstory from the AgentConfig defined in _build_agent()
            # so the judge knows the agent's identity and objective.
            _role = "Codebase Q&A Specialist"
            _goal = (
                "Provide comprehensive, well-structured answers to questions about the "
                "codebase by systematically exploring code, understanding context, and "
                "delivering thorough explanations grounded in actual code."
            )
            _backstory = (
                "You are an expert codebase analyst and Q&A specialist with deep expertise "
                "in systematically exploring and understanding codebases."
            )
            parts.append(f"# Agent: {_role}\n\n**Goal**: {_goal}\n\n**Backstory**: {_backstory}")
            # Append the full task prompt (the main workflow instructions)
            task_prompt = getattr(mod, "qna_task_prompt", None)
            if task_prompt:
                parts.append(task_prompt)
            if parts:
                print(f"[INFO] Loaded agent instructions from {module_path} (qna_task_prompt)")
                return "\n\n".join(parts)
        except Exception as exc:
            print(f"[WARN] Could not import agent module '{module_path}': {exc}")

    return ""


def _load_jsonl_session_for_case(agent_id: str, conversation_id: str) -> str:
    """Read the logfire JSONL trace for one conversation and return a plain-text
    session narrative.

    File location: .traces/<agent_id>/<conversation_id>.jsonl

    Delegates actual parsing to ``dump_session_log.jsonl_to_session_log`` so the
    conversion logic lives in one place and can also be invoked standalone via::

        python dump_session_log.py .traces/codebase_qna_agent/<id>.jsonl --output session.txt

    Returns an empty string if the file does not exist or contains no chat spans.
    """
    from dump_session_log import jsonl_to_session_log
    from app.modules.intelligence.tracing.logfire_tracer import TRACES_DIR

    # Same path-segment sanitisation used by ConversationFileExporter
    def _seg(v: str) -> str:
        return (v.strip() or "unknown").replace("/", "_").replace("\\", "_")

    jsonl_path = TRACES_DIR / _seg(agent_id) / f"{_seg(conversation_id)}.jsonl"
    return jsonl_to_session_log(jsonl_path)


def generate_report(qna_results: dict, project_id: str, model_name: str, output: str):
    overall = qna_results["overall_score"]
    lines = [
        "# QnA Evaluation Report",
        "",
        f"**Project**: potpie-qna (project={project_id}, {qna_results['total_cases']} cases)",
        f"**Model**: {model_name}",
        f"**Date**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "## Overall Score",
        "",
        f"**{overall:.1%}**",
        "",
    ]
    for name, score in qna_results["metrics_summary"].items():
        status = "PASS" if score >= 0.5 else "FAIL"
        lines += [f"### {name}", "", f"**Score**: {score:.1%}  [{status}]", ""]

    report = "\n".join(lines) + "\n## Per-Case Results\n\n"
    for i, case_result in enumerate(qna_results["cases"]):
        status = "PASS" if case_result["overall_score"] >= 0.5 else "FAIL"
        report += f"### Case {i+1}: [{status}] {case_result['overall_score']:.0%}\n\n"
        report += f"**Q**: {case_result['question']}\n\n"
        if case_result.get("answer"):
            report += f"**A**: {case_result['answer']}\n\n"
        if case_result.get("retrieval_context"):
            report += "**Retrieved Context**:\n\n"
            for j, chunk in enumerate(case_result["retrieval_context"]):
                report += f"<details><summary>Chunk {j+1}</summary>\n\n```\n{chunk[:500]}{'...' if len(chunk) > 500 else ''}\n```\n\n</details>\n\n"
        for metric_name, data in case_result.get("metrics", {}).items():
            report += f"- {metric_name}: {data['score']:.0%}"
            if data.get("reason"):
                report += f" — {data['reason'][:200]}"
            report += "\n"
        report += "\n"

    Path(output).write_text(report)
    print(f"[PASS] Report saved to: {output}")


def main():
    parser = argparse.ArgumentParser(description="Potpie QnA Agent Evaluator")
    parser.add_argument("--cases", required=True, help="YAML file with questions and optional golden references (expected_output or golden_answer)")
    parser.add_argument("--project-id", default=None, help="Potpie project ID (or use --repo)")
    parser.add_argument("--repo", default=None, help="Repo name to auto-resolve project ID")
    parser.add_argument("--agent-id", default="codebase_qna_agent")
    parser.add_argument("--user-id", default=os.environ.get("POTPIE_USER_ID", "defaultuser"))
    parser.add_argument("--model", default=None, help="LLM model for scoring")
    parser.add_argument("--output", default="score.md")
    parser.add_argument(
        "--debug-log", default=None, metavar="FILE",
        help="Append per-rubric LLM judge trace (rubric text, task output, score) "
             "to FILE for debugging metric results.",
    )
    parser.add_argument(
        "--session-logs-dir", default=None, metavar="DIR",
        help=(
            "Directory for plain-text session log files (<conversation_id>.txt). "
            "Defaults to .traces/<agent-id>/ inside the repo root — the same "
            "directory where logfire writes the source JSONL files. "
            "On first run the evaluator converts each JSONL to .txt and saves it "
            "here; subsequent runs load the cached .txt directly without re-parsing."
        ),
    )
    parser.add_argument(
        "--skip-metrics", nargs="+", default=[], metavar="METRIC",
        help=(
            "One or more metric names to skip (e.g. AgentBehaviorCompliance). "
            "Skipped metrics are excluded from scoring and the report. "
            "Valid names: AnswerRelevancy, Faithfulness, ContextualRelevancy, "
            "ContextualPrecision, ContextualRecall, AgentBehaviorCompliance."
        ),
    )
    parser.add_argument(
        "--max-cases", type=int, default=None, metavar="N",
        help=(
            "Limit evaluation to the first N cases from the dataset. "
            "Useful for fast smoke-tests (e.g. --max-cases 1). "
            "When omitted all cases are evaluated."
        ),
    )
    args = parser.parse_args()

    valid_metric_names = [
        "AnswerRelevancy",
        "Faithfulness",
        "ContextualRelevancy",
        "ContextualPrecision",
        "ContextualRecall",
        "AgentBehaviorCompliance",
    ]
    valid_metric_name_set = set(valid_metric_names)
    if args.skip_metrics:
        normalized_skip_metrics = []
        seen_skip_metrics = set()
        unknown_skip_metrics = []
        for metric_name in args.skip_metrics:
            if metric_name not in valid_metric_name_set:
                unknown_skip_metrics.append(metric_name)
                continue
            if metric_name in seen_skip_metrics:
                continue
            seen_skip_metrics.add(metric_name)
            normalized_skip_metrics.append(metric_name)

        if unknown_skip_metrics:
            print(
                "[FAIL] Unknown metric name(s) for --skip-metrics: "
                f"{', '.join(unknown_skip_metrics)}. "
                f"Valid names: {', '.join(valid_metric_names)}"
            )
            sys.exit(1)

        args.skip_metrics = normalized_skip_metrics
        if args.skip_metrics:
            print(f"[INFO] Skipping metrics: {', '.join(args.skip_metrics)}")

    # Default session-logs-dir: same folder as the source JSONL traces so that
    # converted .txt files sit alongside their origin .jsonl files.
    if not args.session_logs_dir:
        args.session_logs_dir = str(_REPO_ROOT / ".traces" / args.agent_id)

    if not args.project_id and not args.repo:
        print("[FAIL] Provide either --project-id or --repo")
        sys.exit(1)

    if not args.project_id:
        print(f"[INFO] Resolving project ID for repo: {args.repo}")
        args.project_id = asyncio.run(resolve_project_id(args.repo, args.user_id))
        print(f"[INFO] Resolved project ID: {args.project_id}")

    # Import evaluator (uses pydantic_evals + CopilotModel, no deepeval)
    try:
        from evaluators.qna_evaluator import QnAEvaluator, set_debug_log
    except ImportError as e:
        print(f"[FAIL] Could not import QnAEvaluator: {e}")
        sys.exit(1)

    if args.debug_log:
        set_debug_log(args.debug_log)
        print(f"[INFO] Debug log: {args.debug_log}")
        _p = Path(args.debug_log)
        # Raw litellm I/O goes to a separate file with a .litellm suffix
        _litellm_log = None
        try:
            from app.modules.intelligence.provider.litellm_model import set_litellm_session_log
            _litellm_log = str(_p.with_suffix("")) + ".litellm" + _p.suffix
            set_litellm_session_log(_litellm_log)
            print(f"[INFO] LiteLLM session log: {_litellm_log}")
        except ImportError:
            pass
        # Raw Copilot SDK I/O goes to a separate file with a .copilot suffix
        _copilot_log = None
        try:
            from app.modules.intelligence.provider.copilot_model import set_copilot_session_log
            _copilot_log = str(_p.with_suffix("")) + ".copilot" + _p.suffix
            set_copilot_session_log(_copilot_log)
            print(f"[INFO] Copilot session log: {_copilot_log}")
        except ImportError:
            pass
    else:
        _litellm_log = None
        _copilot_log = None

    questions = load_questions(args.cases)
    if not questions:
        print("[FAIL] No valid questions found")
        sys.exit(1)

    if args.max_cases is not None:
        if args.max_cases < 1:
            print(f"[FAIL] --max-cases must be a positive integer (got {args.max_cases})")
            sys.exit(1)
        questions = questions[:args.max_cases]
        if not questions:
            print("[FAIL] No questions remain after applying --max-cases")
            sys.exit(1)
        print(f"[INFO] Fast mode: capped to {len(questions)} case(s) (--max-cases {args.max_cases})")

    print(f"\n[INFO] Collecting answers from '{args.agent_id}' (project={args.project_id})...")
    cases = asyncio.run(collect_answers(questions, args.project_id, args.agent_id, args.user_id))

    valid_cases = [c for c in cases if c["answer"].strip()]
    if not valid_cases:
        print("[FAIL] All agent responses were empty")
        sys.exit(1)
    if len(valid_cases) < len(cases):
        print(f"[WARN] {len(cases) - len(valid_cases)} cases skipped (empty answers)")

    # ── Step 1: load per-case session logs ──────────────────────────────────
    # Priority:
    #   a) Pre-dumped .txt file in --session-logs-dir (produced by dump_session_log.py)
    #   b) Live JSONL trace from .traces/<agent_id>/<conversation_id>.jsonl
    # Must happen BEFORE resolving agent_instructions so we can extract the
    # system prompt the agent actually received from the first trace.
    n_with_log = 0
    _pre_logs_dir = Path(args.session_logs_dir) if args.session_logs_dir else None
    for c in valid_cases:
        conv_id = c.get("_conversation_id")
        if not conv_id:
            continue
        log = ""
        txt_path = _pre_logs_dir / f"{conv_id}.txt" if _pre_logs_dir else None
        # (a) Pre-dumped txt file
        if txt_path and txt_path.exists():
            try:
                log = txt_path.read_text(encoding="utf-8", errors="replace")
                if log.strip():
                    print(f"    [INFO] Loaded pre-dumped session log: {txt_path.name}")
                else:
                    log = ""
            except OSError as exc:
                print(f"    [WARN] Could not read {txt_path}: {exc}")
        # (b) Generate from JSONL; save to --session-logs-dir if set
        if not log:
            log = _load_jsonl_session_for_case(args.agent_id, conv_id)
            if log and txt_path:
                try:
                    txt_path.parent.mkdir(parents=True, exist_ok=True)
                    txt_path.write_text(log, encoding="utf-8")
                    print(f"    [INFO] Generated and saved session log: {txt_path.name}")
                except OSError as exc:
                    print(f"    [WARN] Could not save session log to {txt_path}: {exc}")
        if log:
            c["session_log"] = log
            c["session_log_path"] = str(txt_path) if (txt_path and txt_path.exists()) else None
            n_with_log += 1
    if n_with_log:
        print(f"[INFO] Loaded session logs for {n_with_log}/{len(valid_cases)} cases (AgentBehaviorCompliance enabled)")
    else:
        print("[INFO] No session logs found — AgentBehaviorCompliance will be skipped")

    # If AgentBehaviorCompliance is explicitly skipped, strip session logs so
    # QnAEvaluator never runs it regardless of what was loaded above.
    if "AgentBehaviorCompliance" in args.skip_metrics:
        for c in valid_cases:
            c.pop("session_log", None)
            c.pop("session_log_path", None)
        n_with_log = 0
        print("[INFO] AgentBehaviorCompliance skipped (--skip-metrics)")

    # ── Step 2: resolve agent instructions for AgentBehaviorCompliance ───────
    # Priority order:
    #   1. [SYSTEM INSTRUCTIONS] block in the session log — the actual system
    #      prompt the agent received (role + goal + backstory + task prompt
    #      combined); most accurate source because it matches what was sent.
    #   2. SKILL.md / agent module fallback via _load_skill_instructions() —
    #      used when no session log is available (e.g. logfire disabled).
    #   3. Skip with warning — AgentBehaviorCompliance is omitted.
    agent_instructions: str | None = None

    # Try extracting from the first available session log.
    for c in valid_cases:
        log = c.get("session_log", "")
        if log:
            extracted = _extract_system_instructions_from_log(log)
            if extracted:
                agent_instructions = extracted
                print("[INFO] Loaded agent instructions from session log [SYSTEM INSTRUCTIONS] block")
                break

    # Fallback: SKILL.md or agent module import.
    if not agent_instructions:
        agent_instructions = _load_skill_instructions(args.agent_id) or None

    if agent_instructions:
        for c in valid_cases:
            c["agent_instructions"] = agent_instructions
    elif n_with_log:
        print(f"[WARN] No agent instructions found for '{args.agent_id}' — AgentBehaviorCompliance will be skipped")

    n_metrics = 6 if n_with_log else 5
    n_metrics -= len([m for m in args.skip_metrics if m != "AgentBehaviorCompliance"])  # already handled above
    print(f"\n[INFO] Scoring {len(valid_cases)} cases with QnAEvaluator ({n_metrics} metrics)...")
    evaluator = QnAEvaluator(model=args.model, skip_metrics=set(args.skip_metrics))
    results = evaluator.evaluate_cases(valid_cases)

    model_name = args.model or os.environ.get("LITELLM_MODEL_NAME") or os.environ.get("CHAT_MODEL", "default")
    print("\n[INFO] Generating report...")
    generate_report(results, args.project_id, model_name, args.output)

    overall = results["overall_score"]
    passed = results["passed_cases"]
    total = results["total_cases"]
    print(f"\n{'='*60}")
    print("QnA EVALUATION SUMMARY")
    print(f"{'='*60}")
    print(f"  Overall Score : {overall:.1%}")
    print(f"  Cases Passed  : {passed}/{total}")
    for name, score in results["metrics_summary"].items():
        status = "PASS" if score >= 0.5 else "FAIL"
        print(f"  [{status}] {name}: {score:.1%}")
    print(f"{'='*60}\n")

    sys.exit(0 if overall >= 0.5 else 1)


if __name__ == "__main__":
    main()
