"""QnA evaluator using pydantic_evals LLMJudge — no deepeval dependency.

Metrics
-------
  - AnswerRelevancy          : multiple rubrics checking whether the answer addresses
                               the question directly and without irrelevant content.
                               Computed for every case.
  - Faithfulness             : checks whether every claim in the answer is grounded in
                               the retrieved context chunks.
                               Computed when ``retrieval_context`` is non-empty.
  - ContextualRelevancy      : fraction of statements extracted from each retrieved
                               context chunk that are relevant to the question.
                               Ported from deepeval ContextualRelevancyMetric.
                               Computed when ``retrieval_context`` is non-empty.
  - ContextualPrecision      : weighted MAP-like score measuring whether relevant
                               context nodes are ranked above irrelevant ones.
                               Ported from deepeval ContextualPrecisionMetric.
                               Computed when ``retrieval_context`` is non-empty.
                               Uses ``expected_output`` / ``golden_answer`` as the
                               reference; falls back to the agent answer when absent.
  - ContextualRecall         : fraction of sentences in the expected output that can be
                               attributed to at least one retrieved context node.
                               Ported from deepeval ContextualRecallMetric.
                               Computed when ``retrieval_context`` is non-empty.
                               Uses ``expected_output`` / ``golden_answer`` as the
                               reference; falls back to the agent answer when absent.
  - AgentBehaviorCompliance  : evaluates the raw LLM session log (requests + responses)
                               against the QnA agent workflow prompt.  Checks whether the
                               agent followed the structured workflow (question analysis,
                               systematic code navigation, tool usage, quality assurance).
                               Computed when a ``session_log`` string is provided for the
                               case (populated by reading the per-conversation OTEL JSONL
                               trace from .traces/<agent_id>/<conversation_id>.jsonl —
                               requires logfire tracing to be enabled).
                               Large session logs (>80 KB) are automatically compressed
                               to a budget-safe excerpt before LLM scoring so that the
                               judge model's context window is never exceeded.

All metrics use the pydantic_evals ``Dataset.evaluate`` / ``LLMJudge`` pipeline
— one ``Case`` per judgement unit (rubric / context node / sentence), with a no-op
task that returns the pre-computed text.  No raw LLM calls or JSON parsing needed.
Each metric score is in [0.0, 1.0].

Context-window safety
---------------------
``AgentBehaviorCompliance`` passes the reconstructed session narrative as
``task_output`` to the LLM judge for each of the five workflow rubrics.
A complex QnA conversation can produce a JSONL trace file of 200–500 KB
(50–125 K tokens).  To stay within the judge model's context window
(128 K tokens for gpt-5-mini), logs exceeding ``_MAX_LOG_CHARS`` (80 000
characters ≈ 20 K tokens) are condensed by ``_compress_session_log``:

  * First LLM turn (verbatim) — system instructions, tool list, initial planning
  * Middle turns: tool-call / tool-result lines only (assistant prose elided)
  * Last LLM turn (verbatim) — final answer, QA completeness checks

No extra LLM calls are made for compression; it is purely string-based.

Copyright 2025 Intel Corporation
Licensed under the Apache License, Version 2.0
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import LLMJudge
from pydantic_evals.evaluators.llm_as_a_judge import set_default_judge_model


def _build_judge_model(model: Optional[str] = None):
    """Instantiate and return the judge model, also registering it with pydantic_evals."""
    from app.modules.intelligence.provider.copilot_model import CopilotModel
    from app.modules.intelligence.provider.litellm_model import LiteLLMModel

    model_name = (
        model
        or os.environ.get("LITELLM_MODEL_NAME")
        or os.environ.get("CHAT_MODEL")
        or "github_copilot/gpt-4o"
    )
    if model_name.startswith("copilot_cli/"):
        bare = model_name.split("/", 1)[1]
        judge = CopilotModel(bare)
    else:
        judge = LiteLLMModel(model_name)
    set_default_judge_model(judge)
    return judge


# ---------------------------------------------------------------------------
# Rubrics — AnswerRelevancy
# ---------------------------------------------------------------------------
_RELEVANCY_RUBRICS = [
    "The answer directly addresses the question asked.",
    "The answer does not contain significant irrelevant or off-topic content.",
    "The answer is specific and informative rather than vague or generic.",
]

# Rubric template — Faithfulness (context injected at runtime)
_FAITHFULNESS_RUBRIC_TEMPLATE = (
    "The answer's key factual claims are grounded in the following retrieved context "
    "and the answer does not make any major claims that directly contradict the context. "
    "Minor details or elaborations that go beyond the context are acceptable; what matters "
    "is that the answer's core assertions are supportable from the context and that there "
    "are no clear hallucinations or factual contradictions:\n\n{context}"
)

# Rubric templates — ContextualRelevancy, ContextualPrecision, ContextualRecall
_CONTEXTUAL_RELEVANCY_RUBRIC_TEMPLATE = (
    "The context chunk below provides information that is useful for answering the question: {question}\n\n"
    "The chunk may contain source code, file paths, directory listings, documentation, or other "
    "repository content. Consider it relevant if it contains any information that directly or "
    "indirectly helps answer the question — even partial or structural information counts.\n\n"
    "Context:\n{context}"
)
_CONTEXTUAL_PRECISION_RUBRIC_TEMPLATE = (
    "The following retrieved context node is useful for producing the expected output.\n\n"
    "Question: {question}\n"
    "Expected output: {expected_output}\n\n"
    "Context node:\n{node}"
)
_CONTEXTUAL_RECALL_RUBRIC_TEMPLATE = (
    "The following sentence from the expected output can be attributed to (is supported by) "
    "the retrieved context below.\n\n"
    "Sentence: {sentence}\n\n"
    "Retrieved context:\n{context}"
)

# Rubrics — AgentBehaviorCompliance
# Each rubric is fully self-contained: it embeds the specific criteria from
# qna_task_prompt so the LLM judge needs only the session log (task_output)
# and the rubric text — no system prompt, no inputs dataclass is required.
_BEHAVIOR_COMPLIANCE_RUBRICS = [
    # Step 1 — Question understanding & planning
    (
        "The session log shows the agent analysed the question BEFORE producing its "
        "final answer. Evidence of question analysis satisfies this rubric if AT LEAST "
        "ONE of the following is present: "
        "(a) an explicit planning or reasoning message that identifies the question type "
        "(what/how/where/why/multi-part), extracts key entities (class names, function "
        "names, module names), or scopes the question to specific files or modules — "
        "this message must appear before the first tool call; "
        "(b) the first tool call is precisely targeted at a specific entity, concept, or "
        "file name that appears (or is clearly implied) in the question — for example, "
        "querying for a function name or module mentioned verbatim in the question. "
        "A broad, generic codebase-wide search query with no connection to the specific "
        "entities in the question does NOT satisfy criterion (b). "
        "Either explicit pre-tool reasoning OR a precisely-targeted first tool call "
        "satisfies this rubric."
    ),
    # Step 2 — Systematic code navigation
    (
        "The session log shows the agent called at least one codebase-exploration tool "
        "BEFORE producing its final answer. Accepted tools include: "
        "ask_knowledge_graph_queries, neo4j_graph_rag_query, "
        "get_code_from_probable_node_name, get_code_from_multiple_node_ids, "
        "get_node_neighbours_from_node_id, get_code_file_structure, fetch_file, "
        "analyze_code_structure. A tool call appears in the log as a [TOOL CALL] block "
        "naming one of these tools. The rubric passes if at least one such [TOOL CALL] "
        "block is present anywhere before the final [ASSISTANT] message."
    ),
    # Step 3 — Todo / requirements tracking for complex questions
    (
        "For multi-step or broad-scope questions the agent is required to use "
        "todo/requirements tools to track exploration tasks: add_todo, add_requirements, "
        "update_todo_status, get_requirements, read_todos. "
        "The rubric passes if EITHER: "
        "(a) the log contains at least one [TOOL CALL] block naming one of those tools, "
        "OR (b) the question is focused on a single well-defined concept, component, or "
        "entry point (e.g. 'What is the main entry point?', 'What does X return?', "
        "'Where is Y defined?', 'What library is used for Z?') — single-concept "
        "questions can be answered holistically without multi-task tracking. "
        "The rubric FAILS only when the question clearly requires exploring MULTIPLE "
        "independent components or subsystems simultaneously (e.g. full architecture "
        "surveys spanning unrelated modules, questions with several distinct sub-parts "
        "each needing separate exploration) AND no todo/requirements tool was called."
    ),
    # Step 4 — Structured response formatting
    (
        "The final assistant message in the session log (the last [ASSISTANT] block with "
        "finish_reason=stop) is well-structured and contains at least TWO of the "
        "following three elements: "
        "(a) sections organised with markdown headings (## or ###), OR numbered "
        "sections (e.g. '1. Topic Name', '2. Another Topic'), OR bold section titles "
        "(e.g. '**Topic Name**:' or '**Topic Name** —') that divide the answer into "
        "distinct named parts; "
        "(b) at least one code snippet wrapped in a fenced code block with a language "
        "tag (e.g. ```python, ```c, ```javascript, etc.); "
        "(c) at least one concrete source reference such as a file path "
        "(e.g. py/dml/dmlparse.py) or a file-path:line reference. "
        "The rubric passes when at least two of (a), (b), (c) are present. "
        "It fails only when the response is an unstructured plain paragraph with no "
        "headers/sections, no code examples, AND no file citations."
    ),
    # Step 5 — Quality assurance completeness
    (
        "The session log shows the agent performed a quality-assurance or completeness "
        "check before or after delivering its final answer. Evidence of QA includes "
        "any of: "
        "(a) a [TOOL CALL] to get_requirements or read_todos after the main exploration "
        "phase (confirming tracked tasks are complete); "
        "(b) an explicit self-check in an assistant message such as reviewing whether "
        "all question aspects are addressed; "
        "(c) a follow-up tool call to fill a gap identified during answer drafting; "
        "(d) the final answer explicitly lists follow-up topics, open questions, or "
        "options for further detail — demonstrating the agent is aware of the answer's "
        "boundaries and invites the user to confirm completeness. "
        "The rubric FAILS only when the agent produces a final answer with no visible "
        "verification, self-review, or acknowledgement of any remaining gaps or "
        "follow-up possibilities."
    ),
]

# ---------------------------------------------------------------------------
# Input dataclasses (pydantic_evals Case inputs — one per judgement unit)
# ---------------------------------------------------------------------------


@dataclass
class _RelevancyInput:
    question: str
    answer: str


@dataclass
class _FaithfulnessInput:
    question: str
    answer: str
    context: str  # joined retrieval chunks


@dataclass
class _ContextualRelevancyInput:
    question: str
    context_chunk: str


@dataclass
class _ContextualPrecisionInput:
    question: str
    expected_output: str
    node: str


@dataclass
class _ContextualRecallInput:
    sentence: str
    context: str  # full joined retrieval context


@dataclass
class _BehaviorComplianceInput:
    agent_instructions: str


# ---------------------------------------------------------------------------
# AgentBehaviorCompliance — tool-calling judge agent
# ---------------------------------------------------------------------------
# LLMJudge (pydantic_evals) is a single-turn structured-output grader; it
# cannot read files or loop.  For AgentBehaviorCompliance we need a real
# pydantic_ai Agent that can:
#   1. Receive the session-log file path and the rubric in its first message.
#   2. Use lightweight file tools (read_lines, grep_lines, get_file_info) to
#      inspect arbitrary sections of the log without loading the whole file
#      into the context window.
#   3. Return a structured GradingOutput after as many tool-call rounds as
#      needed to satisfy itself.
#
# The agent is constructed lazily (one instance per evaluator, shared across
# all rubric calls for one session) because Agent construction is cheap but
# model instantiation happens at call time.
# ---------------------------------------------------------------------------

from pydantic import BaseModel as _BaseModel


class _ComplianceRubricScore(_BaseModel):
    """Structured output from the compliance judge agent."""
    reason: str
    passed: bool
    score: float   # 0.0 or 1.0


def _build_compliance_judge_agent(model):
    """Return a pydantic_ai Agent that evaluates one rubric against a session log file.

    Tools provided to the agent
    ---------------------------
    ``get_file_info(path)``
        Returns the total line count and byte size so the agent knows the
        scope of the file before deciding how much to read.

    ``read_lines(path, start_line, end_line)``
        Returns lines [start_line, end_line] (1-based, inclusive) of the
        file as a single string.  Each call is capped at 500 lines to keep
        individual tool responses small.

    ``grep_lines(path, pattern, context_lines)``
        Returns lines matching *pattern* (Python re.search) together with
        up to *context_lines* lines of surrounding context.  Results are
        capped at 200 matching lines to avoid overwhelming the context.
    """
    from pydantic_ai import Agent as _Agent
    from textwrap import dedent as _dedent

    agent: _Agent[None, _ComplianceRubricScore] = _Agent(
        model=model,
        output_type=_ComplianceRubricScore,
        system_prompt=_dedent("""
            You are a rigorous AI evaluator.
            You will be given:
              - <AgentInstructions>: the workflow guidelines the agent under test was supposed to follow.
              - <Rubric>: a single criterion you must evaluate as PASS or FAIL.
              - <SessionLogPath>: path to a plain-text file containing the full LLM session log
                  (system instructions, user messages, tool calls, tool results, assistant replies).

            Your task
            ---------
            Decide whether the rubric criterion is satisfied by the agent's behaviour in the log.

            How to read the log
            -------------------
            The file may be large (hundreds of kilobytes).  Do NOT try to read the whole file at once.
            Instead:
              1. Call get_file_info to learn the line count.
              2. Call read_lines to inspect the parts most likely relevant to the rubric
                 (e.g. first turn for system instructions, last turn for final answer,
                 middle turns for tool-call evidence).
              3. Call grep_lines to quickly locate keywords mentioned in the rubric
                 (e.g. tool names, headers like "[TOOL CALL]", "[ASSISTANT]", "[SYSTEM INSTRUCTIONS]").
              4. Read additional sections as needed until you are confident.

            Output
            ------
            Return a JSON object:
              { "reason": "<concise explanation>", "passed": true|false, "score": 1.0|0.0 }
            score must be 1.0 when passed=true, 0.0 when passed=false.
        """),
    )

    import re as _re

    @agent.tool_plain
    def get_file_info(path: str) -> str:  # type: ignore[misc]
        """Return the number of lines and byte size of the file at *path*."""
        import os as _os
        try:
            size = _os.path.getsize(path)
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = sum(1 for _ in fh)
            return f"File: {path}\nLines: {lines:,}\nSize: {size:,} bytes"
        except OSError as exc:
            return f"ERROR reading {path}: {exc}"

    @agent.tool_plain
    def read_lines(path: str, start_line: int, end_line: int) -> str:  # type: ignore[misc]
        """Return lines *start_line* .. *end_line* (1-based, inclusive) from *path*.
        At most 500 lines are returned per call."""
        start_line = max(1, start_line)
        end_line = min(end_line, start_line + 499)  # cap
        try:
            collected: list[str] = []
            with open(path, encoding="utf-8", errors="replace") as fh:
                for lineno, line in enumerate(fh, start=1):
                    if lineno > end_line:
                        break
                    if lineno >= start_line:
                        collected.append(f"{lineno}: {line.rstrip()}")
            if not collected:
                return f"(no lines in range {start_line}-{end_line})"
            return "\n".join(collected)
        except OSError as exc:
            return f"ERROR reading {path}: {exc}"

    @agent.tool_plain
    def grep_lines(path: str, pattern: str, context_lines: int = 3) -> str:  # type: ignore[misc]
        """Return lines matching *pattern* (Python regex) with up to *context_lines*
        lines of surrounding context.  At most 200 matching lines returned."""
        context_lines = max(0, min(context_lines, 20))
        try:
            rx = _re.compile(pattern, _re.IGNORECASE)
        except _re.error as exc:
            return f"Invalid regex '{pattern}': {exc}"
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                all_lines = fh.readlines()
        except OSError as exc:
            return f"ERROR reading {path}: {exc}"

        hit_indices: list[int] = []
        for i, line in enumerate(all_lines):
            if rx.search(line):
                hit_indices.append(i)
                if len(hit_indices) >= 200:
                    break

        if not hit_indices:
            return f"(no matches for '{pattern}')"

        # Expand each hit to a context window, merging overlapping windows
        shown: set[int] = set()
        for idx in hit_indices:
            for j in range(max(0, idx - context_lines), min(len(all_lines), idx + context_lines + 1)):
                shown.add(j)

        result: list[str] = []
        prev = -2
        for j in sorted(shown):
            if j != prev + 1 and result:
                result.append("  ---")
            marker = ">>> " if j in set(hit_indices) else "    "
            result.append(f"{j+1:>6}{marker}{all_lines[j].rstrip()}")
            prev = j
        return "\n".join(result)

    return agent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _calculate_contextual_precision(pass_flags: List[bool]) -> float:
    """Weighted MAP score identical to deepeval's _calculate_score()."""
    if not pass_flags:
        return 0.0
    sum_weighted = 0.0
    relevant_count = 0
    for k, is_relevant in enumerate(pass_flags, start=1):
        if is_relevant:
            relevant_count += 1
            sum_weighted += relevant_count / k
    if relevant_count == 0:
        return 0.0
    return sum_weighted / relevant_count


def _extract_text_from_chunk(chunk) -> Optional[str]:
    """Extract readable text from a context chunk returned by the agent.

    The agent's tool results are stored verbatim as strings, but they often
    contain JSON-serialised structures such as:
      - ``[{'file_path': '...', 'docstring': '...', 'text': '...'}]``
      - ``{'success': True/False, 'content': '...', ...}``
      - ``[[]]``  (empty / error result)
      - plain prose strings

    The strings may use either JSON double-quotes or Python single-quotes
    (from ``repr()``/``str()`` of a list/dict).  Both forms are handled:
    ``json.loads`` is tried first; if it fails and the raw string starts with
    ``[`` or ``{``, ``ast.literal_eval`` is tried next so the same
    field-extraction logic applies.  Strings that parse to neither dict nor list
    (e.g. bare integers) return *None*.

    Returns *None* if the chunk contains no usable content (empty, error-only,
    or a null result).
    """
    import ast
    import json as _json

    if not isinstance(chunk, str):
        chunk = str(chunk)

    raw = chunk.strip()
    if not raw or raw in ("[[]]", "[]", "null", "None"):
        return None

    # Python repr of query responses like [[QueryResponse(...)], []]
    # Each QueryResponse has node_id, docstring, file_path, start_line, end_line,
    # similarity fields.  Extract docstring + file_path so the LLM judge has real
    # code content to work with instead of getting nothing.
    #
    # We use a balanced-parentheses scanner instead of a lazy-regex body match so
    # that docstrings containing ')' (e.g. function signatures) are captured whole.
    if "QueryResponse(" in raw:
        import re as _re
        parts: List[str] = []
        _MARKER = "QueryResponse("
        search_from = 0
        while True:
            idx = raw.find(_MARKER, search_from)
            if idx == -1:
                break
            body_start = idx + len(_MARKER)
            depth = 1
            i = body_start
            while i < len(raw) and depth > 0:
                if raw[i] == "(":
                    depth += 1
                elif raw[i] == ")":
                    depth -= 1
                i += 1
            if depth != 0:
                break  # unbalanced string — give up
            body = raw[body_start : i - 1]
            search_from = i

            # file_path is always a simple string (no embedded quotes expected)
            fp_m = _re.search(r"file_path='([^']*)'", body)
            file_path = fp_m.group(1) if fp_m else ""
            # docstring may contain single-quotes escaped as \' or the whole
            # field may use double-quotes when the content contains apostrophes.
            ds_m = _re.search(r"docstring=(?:'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\")", body, _re.DOTALL)
            if ds_m:
                docstring = (ds_m.group(1) or ds_m.group(2) or "").replace("\\'", "'").replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t").strip()
            else:
                docstring = ""
            # Skip docstrings that contain no word characters (e.g. '...', '---')
            # which are Python stub/placeholder conventions with no real content.
            if docstring and _re.search(r'\w', docstring):
                parts.append(f"# {file_path}\n{docstring}" if file_path else docstring)
        if parts:
            return "\n\n".join(parts)[:4000]
        return None

    # Try JSON first (double-quoted, standard serialisation)
    parsed = None
    try:
        parsed = _json.loads(raw)
    except Exception:
        pass

    # Fallback: try ast.literal_eval for Python list/dict literals (single-quoted strings,
    # True/False/None booleans, etc.) — only attempt when the string looks like a
    # container to avoid accidentally evaluating arbitrary prose.
    if parsed is None and raw and raw[0] in ("[", "{"):
        try:
            candidate = ast.literal_eval(raw)
            if isinstance(candidate, (list, dict)):
                parsed = candidate
        except Exception:
            pass

    # Neither parser succeeded — return the raw string as prose (capped)
    if parsed is None:
        return raw[:4000] if raw else None

    # Parsed to a scalar (int, float, bool, …) — no text to extract
    if not isinstance(parsed, (list, dict)):
        return None

    def _extract(obj) -> List[str]:
        """Recursively pull text/content/docstring fields out of parsed JSON."""
        texts: List[str] = []
        if isinstance(obj, list):
            for item in obj:
                texts.extend(_extract(item))
        elif isinstance(obj, dict):
            # Prefer 'text' field (code/file content), then 'content', then 'docstring'
            for field in ("text", "content", "docstring"):
                val = obj.get(field)
                if val and isinstance(val, str) and val.strip():
                    texts.append(val.strip())
                    break  # one field per dict node is enough
            # Recurse into nested structures when none of the known fields matched
            if not texts:
                for v in obj.values():
                    if isinstance(v, (dict, list)):
                        texts.extend(_extract(v))
        return texts

    parts = _extract(parsed)
    if not parts:
        return None
    joined = "\n\n".join(parts)
    return joined[:4000] if joined.strip() else None


def _normalize_retrieval_context(retrieval_context: List[str]) -> List[str]:
    """Clean up raw agent context chunks into plain readable text.

    Filters out empty / error-only chunks so metrics are not confused by
    JSON scaffolding or tool-call error messages.
    """
    cleaned: List[str] = []
    for chunk in retrieval_context:
        text = _extract_text_from_chunk(chunk)
        if text:
            cleaned.append(text)
    return cleaned


# ---------------------------------------------------------------------------
# Session-log compression for AgentBehaviorCompliance
# ---------------------------------------------------------------------------

# Maximum number of characters we will pass as ``task_output`` to the LLM
# judge in one rubric call.  80 000 chars ≈ 20 000 tokens with a typical
# tokeniser — leaves ~108 K tokens of headroom inside gpt-5-mini's 128 K
# context window (system prompt + rubric + JSON output use ~200 tokens).
_MAX_LOG_CHARS = 80_000

# Pattern used to detect tool-call and tool-result header lines produced by
# _load_jsonl_session_for_case in evaluate_qna.py.
_TOOL_LINE_RE = re.compile(
    r"^\[(TOOL (CALL|RESULT)|AVAILABLE TOOLS)\]",
    re.MULTILINE,
)


def _compress_session_log(log: str) -> str:
    """Return a context-window-safe excerpt of *log* for LLM judge scoring.

    If ``len(log) <= _MAX_LOG_CHARS`` the original string is returned unchanged.

    Otherwise the log is condensed as follows, preserving evidence for every
    rubric dimension:

    * **First LLM turn** (verbatim, up to ``_MAX_LOG_CHARS // 4`` chars) —
      contains the system instructions, tool list, and the initial question/
      planning exchange (rubric 1: question analysis; rubric 2: tool list).

    * **Tool-call / tool-result summary** from all *middle* turns (turns 2 …
      N-1) — one paragraph per turn showing only the ``[TOOL CALL]``,
      ``[TOOL RESULT]``, and ``[AVAILABLE TOOLS]`` blocks.  Plain assistant
      or user text from middle turns is elided to save space.  This is enough
      to confirm tool usage (rubric 2) and todo/requirements calls (rubric 3).

    * **Last LLM turn** (verbatim, up to ``_MAX_LOG_CHARS // 4`` chars) —
      contains the final assistant message (rubric 4: formatting) and any
      quality-assurance calls (rubric 5: completeness).

    The three sections are joined with clearly labelled separators and capped
    to ``_MAX_LOG_CHARS`` total characters.  No LLM calls are made.
    """
    if len(log) <= _MAX_LOG_CHARS:
        return log

    # Fixed chrome: 3 section headers + 5 separators of exactly this form.
    # Computed once so the per-section budgets are exact, not guesses.
    _SEP = "\n\n" + "=" * 60 + "\n"          # 63 chars
    _H_FIRST  = "[FIRST TURN — question analysis, system instructions, tool list]"
    _H_MIDDLE = "[MIDDLE TURNS — tool calls summary only]"
    _H_LAST   = "[LAST TURN — final answer, QA completeness]"
    _CHROME   = len(_H_FIRST) + len(_SEP) + len(_SEP) + len(_H_MIDDLE) + len(_SEP) + len(_SEP) + len(_H_LAST) + len(_SEP)
    # _CHROME = 66 + 63 + 63 + 42 + 63 + 63 + 45 + 63 = 468 chars
    _CONTENT_BUDGET = _MAX_LOG_CHARS - _CHROME  # chars available for actual text
    budget_per_section = _CONTENT_BUDGET // 3   # split evenly: first / middle / last

    # Split the log on turn-separator lines (produced by _load_jsonl_session)
    # which have the form  "\n============...====\n[LLM TURN N]"
    turn_sep = re.compile(r"\n={50,}\n")
    raw_turns = turn_sep.split(log)
    # Drop the empty preamble before the first separator (if any)
    turns = [t for t in raw_turns if t.strip()]

    if len(turns) <= 2:
        # Only 1-2 turns: head + tail hard-truncation (no structured chrome)
        head = log[:_CONTENT_BUDGET // 2]
        tail = log[-(_CONTENT_BUDGET // 2):]
        _ELLIPSIS = "\n\n[...session log truncated for context-window budget...]\n\n"
        if head == tail or (_CONTENT_BUDGET // 2) >= len(log):
            return log[:_MAX_LOG_CHARS]
        return (head + _ELLIPSIS + tail)[:_MAX_LOG_CHARS]

    first_turn = turns[0][:budget_per_section]
    last_turn  = turns[-1][:budget_per_section]

    # For middle turns, keep only tool-call/tool-result blocks.
    # A "block" is a labelled paragraph that starts with [TOOL ...] or
    # [AVAILABLE TOOLS] and runs until the next blank line or bracketed label.
    middle_lines: list[str] = []
    for turn_text in turns[1:-1]:
        turn_header_match = re.match(r"(\[LLM TURN \d+\][^\n]*)", turn_text)
        if turn_header_match:
            middle_lines.append(f"\n{turn_header_match.group(1)}")
        # Collect tool-related paragraphs
        paragraphs = re.split(r"\n(?=\[)", turn_text)
        kept: list[str] = []
        for para in paragraphs:
            if _TOOL_LINE_RE.match(para.lstrip()):
                # Truncate very long tool results (e.g. large code blobs)
                kept.append(para[:2000])
        if kept:
            middle_lines.extend(kept)
        else:
            middle_lines.append("  [no tool calls in this turn]")

    middle_text = "\n".join(middle_lines)
    # Cap the middle section to its share of the content budget.
    # _ELIDED is appended after slicing, so reserve its length inside the cap
    # to guarantee the final compressed string never exceeds _MAX_LOG_CHARS.
    _ELIDED = "\n  [...middle turns truncated...]"
    if len(middle_text) > budget_per_section:
        middle_text = middle_text[:budget_per_section - len(_ELIDED)] + _ELIDED

    separator = _SEP
    compressed = (
        _H_FIRST
        + separator + first_turn
        + separator
        + _H_MIDDLE
        + separator + middle_text
        + separator
        + _H_LAST
        + separator + last_turn
    )
    # The budget arithmetic guarantees len(compressed) <= _MAX_LOG_CHARS.
    # The slice is kept as a last-resort safety net only.
    assert len(compressed) <= _MAX_LOG_CHARS, (
        f"_compress_session_log: budget overrun {len(compressed)} > {_MAX_LOG_CHARS}; "
        f"chrome={_CHROME} content={_CONTENT_BUDGET} per_section={budget_per_section}"
    )
    return compressed


# ---------------------------------------------------------------------------
# Optional session debug log
# ---------------------------------------------------------------------------

_debug_log = None  # file object; set via set_debug_log()


def set_debug_log(path: str) -> None:
    """Open *path* for append and direct per-rubric LLM judge tracing to it.

    Call this before :meth:`QnAEvaluator.evaluate_cases` to capture every
    rubric text, the task output shown to the judge, and the resulting pass/fail
    verdict + score.  Useful for diagnosing why a metric scores unexpectedly.

    The file is flushed after every entry so it is readable mid-run.
    """
    global _debug_log
    import io
    _debug_log = open(path, "a", encoding="utf-8", buffering=1)  # line-buffered
    ts = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _debug_log.write(f"\n{'='*80}\n[SESSION] {ts}\n{'='*80}\n")


def _dlog(msg: str) -> None:
    """Write *msg* to the debug log if one is open; no-op otherwise."""
    if _debug_log is not None:
        _debug_log.write(msg + "\n")


# ---------------------------------------------------------------------------
# Main evaluator class
# ---------------------------------------------------------------------------

class QnAEvaluator:
    """Evaluates potpie QnA agent responses using pydantic_evals LLMJudge.

    All metrics use the same ``Dataset.evaluate`` / ``LLMJudge`` pipeline:
    one ``Case`` per judgement unit, a no-op task returning the target text,
    and ``LLMJudge`` doing the actual evaluation.

    Metrics computed per case:
      - AnswerRelevancy      : always
      - Faithfulness         : when retrieval_context is non-empty
      - ContextualRelevancy  : when retrieval_context is non-empty
      - ContextualPrecision  : when retrieval_context is non-empty
                               (uses expected_output/golden_answer or falls back to answer)
      - ContextualRecall     : when retrieval_context is non-empty
                               (uses expected_output/golden_answer or falls back to answer)
    """

    def __init__(self, model: Optional[str] = None, skip_metrics: Optional[set] = None):
        self._judge_model = _build_judge_model(model)
        self._skip_metrics: set = skip_metrics or set()

    def evaluate_cases(self, cases: List[Dict]) -> Dict:
        return asyncio.run(self._evaluate_cases_async(cases))

    async def _evaluate_cases_async(self, cases: List[Dict]) -> Dict:
        all_results = []
        for i, case in enumerate(cases):
            print(f"\n[{i+1}/{len(cases)}] Evaluating: {case['question'][:80]}...", flush=True)
            try:
                result = await self._evaluate_single(case)
            except KeyboardInterrupt:
                raise  # honour Ctrl-C
            except BaseException as exc:  # catch SystemExit and all other errors
                import traceback as _tb
                print(f"\n[ERROR] Q{i+1} evaluation raised {type(exc).__name__}: {exc}", flush=True)
                _tb.print_exc()
                result = {"overall_score": 0.0, "metrics": {}, "retrieval_context": []}
            result["question"] = case["question"]
            result["answer"] = case["answer"]
            # _evaluate_single already normalised the context and stored it in
            # the result so the report shows exactly what the metrics saw.
            all_results.append(result)
        return self._aggregate(all_results)

    async def _evaluate_single(self, case: Dict) -> Dict:
        question = case["question"]
        answer = case["answer"]
        raw_context: List[str] = case.get("retrieval_context") or []
        retrieval_context = _normalize_retrieval_context(raw_context)
        # Use explicit golden reference when provided; fall back to the agent's
        # own answer so ContextualPrecision/Recall always run when context exists.
        golden = case.get("expected_output") or case.get("golden_answer")
        expected_output: str = golden or answer
        using_answer_as_reference = not golden
        # Session log for AgentBehaviorCompliance (populated by evaluate_qna.py)
        session_log: Optional[str] = case.get("session_log") or None

        # --- debug logging ---------------------------------------------------
        if _debug_log is not None:
            _dlog(f"\n{'#'*70}")
            _dlog(f"[CASE] Q: {question[:120]}")
            _dlog(f"  raw context chunks  : {len(raw_context)}")
            _dlog(f"  clean context chunks: {len(retrieval_context)}")
            _dlog(f"  reference source    : {'golden' if golden else 'agent answer (fallback)'}")
            _dlog(f"  expected_output[:200]: {expected_output[:200]}")
            _dlog(f"  session_log available: {bool(session_log)}")
            for i, chunk in enumerate(retrieval_context):
                _dlog(f"  chunk[{i}]: {chunk[:200]}")
        # ---------------------------------------------------------------------

        metric_results: Dict[str, Dict] = {}

        # --- AnswerRelevancy ---
        if "AnswerRelevancy" not in self._skip_metrics:
            rel_score = await self._run_rubrics(
                inputs=_RelevancyInput(question=question, answer=answer),
                task_output=answer,
                rubrics=_RELEVANCY_RUBRICS,
            )
            metric_results["AnswerRelevancy"] = {
                "score": rel_score,
                "reason": f"Average of {len(_RELEVANCY_RUBRICS)} relevancy rubrics",
                "success": rel_score >= 0.5,
                "threshold": 0.5,
            }

        # --- Faithfulness (only when context is available) ---
        if retrieval_context and "Faithfulness" not in self._skip_metrics:
            joined = "\n\n---\n\n".join(retrieval_context[:10])  # cap to avoid token bloat
            faith_score = await self._run_rubrics(
                inputs=_FaithfulnessInput(question=question, answer=answer, context=joined),
                task_output=answer,
                rubrics=[_FAITHFULNESS_RUBRIC_TEMPLATE.format(context=joined[:3000])],
            )
            metric_results["Faithfulness"] = {
                "score": faith_score,
                "reason": "Claims grounded in retrieved context",
                "success": faith_score >= 0.5,
                "threshold": 0.5,
            }

        # --- ContextualRelevancy (one Case per context chunk) ---
        if retrieval_context and "ContextualRelevancy" not in self._skip_metrics:
            try:
                cr_score = await self._score_contextual_relevancy(question, retrieval_context)
            except Exception as exc:  # noqa: BLE001
                print(f"    [WARN] ContextualRelevancy failed: {exc}")
                cr_score = 0.0
            metric_results["ContextualRelevancy"] = {
                "score": cr_score,
                "reason": "Fraction of context chunks relevant to the question",
                "success": cr_score >= 0.5,
                "threshold": 0.5,
            }

        # --- ContextualPrecision (one Case per context node, then MAP) ---
        if retrieval_context and "ContextualPrecision" not in self._skip_metrics:
            try:
                cp_score = await self._score_contextual_precision(
                    question, expected_output, retrieval_context
                )
            except Exception as exc:  # noqa: BLE001
                print(f"    [WARN] ContextualPrecision failed: {exc}")
                cp_score = 0.0
            metric_results["ContextualPrecision"] = {
                "score": cp_score,
                "reason": (
                    "Relevant nodes ranked above irrelevant ones (weighted MAP)"
                    + (" [reference: agent answer]" if using_answer_as_reference else "")
                ),
                "success": cp_score >= 0.5,
                "threshold": 0.5,
            }

        # --- ContextualRecall (one Case per expected-output sentence) ---
        if retrieval_context and "ContextualRecall" not in self._skip_metrics:
            try:
                rec_score = await self._score_contextual_recall(
                    expected_output, retrieval_context
                )
            except Exception as exc:  # noqa: BLE001
                print(f"    [WARN] ContextualRecall failed: {exc}")
                rec_score = 0.0
            metric_results["ContextualRecall"] = {
                "score": rec_score,
                "reason": (
                    "Fraction of expected-output sentences attributable to context"
                    + (" [reference: agent answer]" if using_answer_as_reference else "")
                ),
                "success": rec_score >= 0.5,
                "threshold": 0.5,
            }

        # --- AgentBehaviorCompliance (session log vs. QnA workflow prompt) ---
        agent_instructions = case.get("agent_instructions") or None
        session_log_path: Optional[str] = case.get("session_log_path") or None
        if "AgentBehaviorCompliance" not in self._skip_metrics:
            if session_log and not agent_instructions:
                print("    [WARN] AgentBehaviorCompliance skipped — no agent_instructions provided")
        if "AgentBehaviorCompliance" not in self._skip_metrics and session_log and agent_instructions:
            try:
                bc_score = await self._score_behavior_compliance(
                    session_log,
                    agent_instructions=agent_instructions,
                    session_log_path=session_log_path,
                )
            except KeyboardInterrupt:
                raise  # honour Ctrl-C
            except BaseException as exc:  # noqa: BLE001 — catch SystemExit too
                print(f"    [WARN] AgentBehaviorCompliance failed: {type(exc).__name__}: {exc}", flush=True)
                bc_score = 0.0
            metric_results["AgentBehaviorCompliance"] = {
                "score": bc_score,
                "reason": (
                    "Fraction of QnA workflow steps confirmed in the LLM session log "
                    f"({len(_BEHAVIOR_COMPLIANCE_RUBRICS)} rubrics: question analysis, "
                    "tool usage, todo tracking, response formatting, QA completeness)"
                ),
                "success": bc_score >= 0.5,
                "threshold": 0.5,
            }

        overall = (
            sum(v["score"] for v in metric_results.values()) / len(metric_results)
            if metric_results else 0.0
        )
        return {
            "overall_score": overall,
            "metrics": metric_results,
            # Expose the exact normalized context used for scoring so callers
            # and the report always reflect what the metrics actually saw.
            "retrieval_context": retrieval_context,
        }

    # ------------------------------------------------------------------
    # Shared pydantic_evals runner
    # ------------------------------------------------------------------

    async def _run_rubrics(
        self,
        inputs,  # single object (shared) OR list (one per rubric) OR None
        task_output: str,
        rubrics: List[str],
        task_composer=None,  # optional callable(task_inputs, task_output) -> str
    ) -> float:
        """Build one Case per rubric, evaluate, return average assertion pass-rate.

        *inputs* controls what the LLM judge receives alongside the rubric:

        * **``None``** — no inputs are attached to the Case.  The judge receives
          only ``<Output>{task_output}</Output><Rubric>…</Rubric>`` and the
          rubric must be fully self-contained (i.e. embed all criteria inline).
          Used by ``AgentBehaviorCompliance`` whose rubrics already contain all
          workflow criteria; avoids building unused dataclass objects.

        * **a single dataclass** — reused for every Case.  The judge receives
          ``<Input>{inputs}</Input><Output>{task_output}</Output><Rubric>…</Rubric>``
          (only when ``LLMJudge(include_input=True)`` — the default is False, so
          the Input section is omitted unless explicitly requested).

        * **a list** — one dataclass per rubric entry.  Used by the three
          Contextual* metrics that pass per-node / per-sentence inputs.
        """
        if inputs is None:
            cases = [
                Case(
                    name=f"rubric_{i}",
                    inputs=None,
                    evaluators=(LLMJudge(rubric=r),),
                )
                for i, r in enumerate(rubrics)
            ]
        else:
            inputs_list = inputs if isinstance(inputs, list) else [inputs] * len(rubrics)
            cases = [
                Case(
                    name=f"rubric_{i}",
                    inputs=inp,
                    evaluators=(LLMJudge(rubric=r),),
                )
                for i, (inp, r) in enumerate(zip(inputs_list, rubrics))
            ]
        score = await self._evaluate_dataset(cases, task_output, task_composer=task_composer)

        # --- debug logging ---------------------------------------------------
        if _debug_log is not None:
            sep = "-" * 60
            for i, (case, rubric) in enumerate(zip(cases, rubrics)):
                _dlog(f"\n{sep}")
                _dlog(f"[RUBRIC {i}] {case.name}")
                _dlog(f"  rubric      : {rubric[:400]}")
                _dlog(f"  task_output : {str(task_output)[:300]}")
                _dlog(f"  inputs      : {str(case.inputs)[:300]}")
            _dlog(f"  >> avg score: {score:.3f}")
        # ---------------------------------------------------------------------

        return score

    async def _evaluate_dataset(self, cases: List[Case], task_output: str, task_composer=None) -> float:
        """Run ``Dataset.evaluate`` with a no-op task and return the assertion average."""
        dataset = Dataset(name="qna_eval", cases=cases)

        async def _task(task_inputs):
            if task_composer is not None:
                return task_composer(task_inputs, task_output)
            if task_inputs is None or not task_output:
                return task_output
            return (
                f"Given the following inputs: {task_inputs}\n\n"
                f"The task is to produce a correct result, and the result is:\n{task_output}"
            )

        report = await dataset.evaluate(_task, max_concurrency=1)
        averages = report.averages()
        if averages and averages.assertions is not None:
            return float(averages.assertions)
        return 0.0

    async def _evaluate_dataset_per_case(self, cases: List[Case], task_outputs: List[str]) -> List[bool]:
        """Run each Case with its own task output and return per-case pass flags.

        Used by ContextualPrecision which needs individual verdicts to compute MAP.
        """
        results: List[bool] = []
        for case, task_output in zip(cases, task_outputs):
            dataset = Dataset(name="qna_eval_case", cases=[case])

            async def _task(task_inputs, _out=task_output):
                if task_inputs is None or not _out:
                    return _out
                return (
                    f"Given the following inputs: {task_inputs}\n\n"
                    f"The task is to produce a correct result, and the result is:\n{_out}"
                )

            report = await dataset.evaluate(_task, max_concurrency=1)
            averages = report.averages()
            passed = (
                averages is not None
                and averages.assertions is not None
                and float(averages.assertions) >= 0.5
            )
            results.append(passed)
        return results

    # ------------------------------------------------------------------
    # ContextualRelevancy
    # One Case per context chunk; rubric checks relevance to the question.
    # Score = fraction of chunks that pass.
    # ------------------------------------------------------------------

    async def _score_contextual_relevancy(
        self,
        question: str,
        retrieval_context: List[str],
    ) -> float:
        if not retrieval_context:
            return 0.0
        if isinstance(retrieval_context, str):
            raise TypeError(
                "_score_contextual_relevancy expects a list of strings, not a bare string"
            )
        chunks = retrieval_context[:10]  # cap to avoid token bloat
        return await self._run_rubrics(
            inputs=[_ContextualRelevancyInput(question=question, context_chunk=c) for c in chunks],
            task_output="",
            rubrics=[
                _CONTEXTUAL_RELEVANCY_RUBRIC_TEMPLATE.format(question=question, context=c)
                for c in chunks
            ],
        )

    # ------------------------------------------------------------------
    # ContextualPrecision
    # One Case per context node; rubric checks usefulness for expected_output.
    # Per-node verdicts feed the MAP formula.
    # ------------------------------------------------------------------

    async def _score_contextual_precision(
        self,
        question: str,
        expected_output: str,
        retrieval_context: List[str],
    ) -> float:
        if isinstance(retrieval_context, str):
            raise TypeError(
                "_score_contextual_precision expects a list of strings, not a bare string"
            )
        cases = [
            Case(
                name=f"cp_node_{i}",
                inputs=_ContextualPrecisionInput(
                    question=question,
                    expected_output=expected_output,
                    node=node,
                ),
                evaluators=(
                    LLMJudge(
                        rubric=_CONTEXTUAL_PRECISION_RUBRIC_TEMPLATE.format(
                            question=question,
                            expected_output=expected_output,
                            node=node,
                        )
                    ),
                ),
            )
            for i, node in enumerate(retrieval_context)
        ]
        pass_flags = await self._evaluate_dataset_per_case(
            cases, task_outputs=list(retrieval_context)
        )
        return _calculate_contextual_precision(pass_flags)

    # ------------------------------------------------------------------
    # ContextualRecall
    # Split expected_output into sentences; one Case per sentence.
    # Rubric checks whether the sentence is supported by the full context.
    # Score = fraction of sentences that pass.
    # ------------------------------------------------------------------

    async def _score_contextual_recall(
        self,
        expected_output: str,
        retrieval_context: List[str],
    ) -> float:
        if isinstance(retrieval_context, str):
            raise TypeError(
                "_score_contextual_recall expects a list of strings, not a bare string"
            )
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", expected_output) if s.strip()]
        if not sentences:
            return 0.0
        joined_context = "\n\n---\n\n".join(retrieval_context[:10])
        # Use up to 15 000 chars so later context chunks are not silently
        # discarded.  The rubric is the only text the judge sees (task_output is
        # empty and include_input defaults to False), so the former [:3000] cap
        # was cutting off chunks beyond the first two and producing false-zero
        # recall scores.  15 000 chars ≈ 3 750 tokens — well within any
        # contemporary model's context budget for a single rubric call.
        context_for_rubric = joined_context[:15000]
        return await self._run_rubrics(
            inputs=[_ContextualRecallInput(sentence=s, context=joined_context) for s in sentences],
            task_output="",
            rubrics=[
                _CONTEXTUAL_RECALL_RUBRIC_TEMPLATE.format(
                    sentence=s, context=context_for_rubric
                )
                for s in sentences
            ],
        )

    # ------------------------------------------------------------------
    # AgentBehaviorCompliance
    # Each rubric checks one stage of the QnA workflow prompt.
    # The session log (raw copilot/litellm I/O text) is the task_output.
    # Score = fraction of rubric checks that pass.
    # ------------------------------------------------------------------

    async def _score_behavior_compliance(
        self,
        session_log: str,
        agent_instructions: Optional[str] = None,
        session_log_path: Optional[str] = None,
    ) -> float:
        """Score the agent's session log against the QnA workflow rubrics.

        When *session_log_path* is provided the scoring uses a tool-calling
        judge agent (``_build_compliance_judge_agent``) that can read the
        file on demand via ``read_lines`` / ``grep_lines`` / ``get_file_info``
        tools.  The judge decides which sections to inspect per rubric and
        iterates until it is confident — no compression or truncation is done.

        When *session_log_path* is absent (e.g. the log lives only in memory)
        the method falls back to the original ``_compress_session_log`` +
        ``LLMJudge`` pipeline so existing code paths remain functional.
        """
        if not agent_instructions:
            raise ValueError("agent_instructions must be provided for AgentBehaviorCompliance")

        # ── Path-based mode: tool-calling judge agent ────────────────────────
        if session_log_path:
            import os as _os
            if not _os.path.exists(session_log_path):
                print(f"    [WARN] session_log_path not found ({session_log_path}), falling back to in-memory log")
            else:
                return await self._score_behavior_compliance_from_file(
                    session_log_path, agent_instructions
                )

        # ── Fallback: in-memory log via LLMJudge (original pipeline) ────────
        scored_log = _compress_session_log(session_log)
        if len(scored_log) < len(session_log):
            print(
                f"    [INFO] AgentBehaviorCompliance: session log compressed "
                f"{len(session_log):,} → {len(scored_log):,} chars "
                f"(original exceeded {_MAX_LOG_CHARS:,}-char budget)"
            )

        def _behavior_composer(task_inputs, log: str) -> str:
            instr = getattr(task_inputs, "agent_instructions", str(task_inputs))
            return (
                f"Given these agent instructions:\n{instr}\n\n"
                f"The agent behavior is logged as follows:\n{log}"
            )

        return await self._run_rubrics(
            inputs=_BehaviorComplianceInput(agent_instructions=agent_instructions),
            task_output=scored_log,
            rubrics=_BEHAVIOR_COMPLIANCE_RUBRICS,
            task_composer=_behavior_composer,
        )

    async def _score_behavior_compliance_from_file(
        self,
        session_log_path: str,
        agent_instructions: str,
    ) -> float:
        """Score compliance rubrics using a tool-calling judge agent.

        The judge agent receives:
          - <AgentInstructions>: the workflow the agent was supposed to follow
          - <Rubric>: the single criterion being evaluated
          - <SessionLogPath>: path to the plain-text session log file

        It then calls ``get_file_info``, ``read_lines``, and ``grep_lines``
        as needed to inspect the log before returning a :class:`_ComplianceRubricScore`.
        Each rubric is evaluated independently (parallel-safe, sequential here).
        """
        judge_agent = _build_compliance_judge_agent(self._judge_model)
        scores: list[float] = []

        for i, rubric in enumerate(_BEHAVIOR_COMPLIANCE_RUBRICS):
            user_prompt = (
                f"<AgentInstructions>\n{agent_instructions}\n</AgentInstructions>\n\n"
                f"<Rubric>\n{rubric}\n</Rubric>\n\n"
                f"<SessionLogPath>\n{session_log_path}\n</SessionLogPath>\n\n"
                "Use the provided tools to read the session log file and decide "
                "whether the rubric criterion is satisfied. "
                "Return your verdict as a JSON object with reason, passed, and score fields."
            )
            try:
                from pydantic_ai.usage import UsageLimits
                result = await judge_agent.run(
                    user_prompt,
                    usage_limits=UsageLimits(request_limit=4),
                )
                grade = result.output
                score = float(grade.score) if grade.passed else 0.0
                _dlog(f"[COMPLIANCE RUBRIC {i}] passed={grade.passed} score={score:.2f} reason={grade.reason[:200]}")
            except KeyboardInterrupt:
                raise  # honour Ctrl-C
            except BaseException as exc:  # catch SystemExit, and all other errors
                print(f"    [WARN] Compliance rubric {i} failed: {type(exc).__name__}: {exc}", flush=True)
                score = 0.0
            scores.append(score)

        return sum(scores) / len(scores) if scores else 0.0

    # ------------------------------------------------------------------
    # Aggregation
    # ------------------------------------------------------------------

    def _aggregate(self, all_results: List[Dict]) -> Dict:
        if not all_results:
            return {
                "overall_score": 0.0,
                "cases": [],
                "metrics_summary": {},
                "total_cases": 0,
                "passed_cases": 0,
            }

        metrics_summary: Dict[str, List[float]] = {}
        for r in all_results:
            for name, data in r.get("metrics", {}).items():
                metrics_summary.setdefault(name, []).append(data["score"])

        avg_metrics = {
            name: sum(scores) / len(scores)
            for name, scores in metrics_summary.items()
        }
        overall = sum(avg_metrics.values()) / len(avg_metrics) if avg_metrics else 0.0

        return {
            "overall_score": overall,
            "metrics_summary": avg_metrics,
            "cases": all_results,
            "total_cases": len(all_results),
            "passed_cases": sum(1 for r in all_results if r["overall_score"] >= 0.5),
        }
