#!/usr/bin/env python3
"""refine_capability_analysis.py — Iterative capability-description quality improvement loop.

Mirrors refine_register_analysis.py but targets analyze_capability_tool.py.

Runs up to MAX_ITERATIONS of a three-session pipeline:

  Session 1  — pydantic-deep agent runs analyze_capability on the wdt device
               (forces a full refresh each iteration).

  Session 2  — Copilot agent calls list_capability tool to fetch the generated
               capability descriptions, then compares them against two spec docs:
                 • wdt_en.md   — register-level hardware spec
                 • project.md  — device-level feature / architecture overview
               Discrepancies are written to cap_evaluation.json.

  Session 3  — Copilot agent reads cap_evaluation.json and applies generic
               (non-device-specific) improvements to analyze_capability_tool.py.

After session 3, tool-file changes are committed with git.
The loop stops early if session 2 reports no issues.

Usage
-----
    # Required arguments: --project-id and --device-name

    # Basic (copilot CLI auto-discovered from COPILOT_CLI_PATH env or SDK bundle):
    python scripts/refine_capability_analysis.py --project-id <project-id> --device-name <device-name>

    # Override CLI path:
    COPILOT_CLI_PATH=/path/to/copilot python scripts/refine_capability_analysis.py --project-id <project-id> --device-name <device-name>

Environment variables
---------------------
    COPILOT_CLI_PATH   — absolute path to the Copilot CLI binary (optional)

CLI parameters (override env vars and defaults)
-----------------------------------------------
    --project-id      ID     potpie project ID to analyse (required)
    --device-name     NAME   DML device name, case-insensitive partial match (required)
    --hw-spec-md      PATH   path to register-level hardware spec markdown
    --project-md      PATH   path to device-level feature/architecture markdown
    --session-timeout SECS   seconds to wait per session (default: 1200)
    --max-iterations  N      maximum refinement iterations (default: 3)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
WORKSPACE_ROOT = Path(__file__).resolve().parent.parent.parent.parent
POTPIE_ROOT = Path(__file__).resolve().parent.parent

HW_SPEC_MD = Path(
    "/nfs/site/disks/ssm_lwang85_001/vp_dev/vp1/.github/skills/autodml"
    "/example-device-specs/wdt/wdt_en.md"
)
PROJECT_MD = Path(
    "/nfs/site/disks/ssm_lwang85_001/vp_dev/vp1/srv-pm/modules/watchdog-timer"
    "/openspec/project.md"
)
TOOL_FILE = (
    POTPIE_ROOT
    / "app/modules/intelligence/tools/simics_device_tools/analyze_capability_tool.py"
)
EVAL_FILE        = WORKSPACE_ROOT / "cap_evaluation.json"
REFINEMENT_LOG   = WORKSPACE_ROOT / "refinement_cap_log.md"

# ---------------------------------------------------------------------------
# Tuning knobs
# ---------------------------------------------------------------------------
SESSION_TIMEOUT: float = float(os.environ.get("SESSION_TIMEOUT", "1200"))
MAX_ITERATIONS:  int   = int(os.environ.get("MAX_ITERATIONS", "3"))

# ---------------------------------------------------------------------------
# Copilot SDK import
# ---------------------------------------------------------------------------
_SDK_REPO = Path("/nfs/site/disks/ssm_lwang85_002/AI/copilot-sdk/python")
if _SDK_REPO.exists() and str(_SDK_REPO) not in sys.path:
    sys.path.insert(0, str(_SDK_REPO))

from copilot import CopilotClient, SubprocessConfig, define_tool  # type: ignore
from copilot.session import PermissionHandler                      # type: ignore


# ---------------------------------------------------------------------------
# Helper — build SubprocessConfig
# ---------------------------------------------------------------------------
def _make_config() -> SubprocessConfig:
    cli_path = os.environ.get("COPILOT_CLI_PATH")
    cfg = SubprocessConfig(
        log_level="debug",
        cli_args=["--log-dir", "./copilot_logs"],
    )
    if cli_path:
        cfg.cli_path = cli_path
    return cfg


# ---------------------------------------------------------------------------
# Helper — extract response text from a SessionEvent
# ---------------------------------------------------------------------------
def _event_text(event) -> str:
    if event is None:
        return ""
    data = getattr(event, "data", None)
    if data is None:
        return ""
    return getattr(data, "content", "") or ""


# ---------------------------------------------------------------------------
# Session 1 — run analyze_capability (forced refresh)
# ---------------------------------------------------------------------------
def run_session_1(iteration: int, project_id: str, device_name: str) -> str:
    """Run analyze_capability via pydantic-deep CLI subprocess (synchronous)."""
    print(f"  [S1] Launching pydantic-deep subprocess …")
    cmd = [
        str(WORKSPACE_ROOT / ".venv" / "bin" / "pydantic-deep"),
        "run",
        (
            f"delegate to analyze_capability tool to analyze the simulated hardware capabilities "
            f"of {device_name} simics device with refresh=true"
        ),
        "--project-id", project_id,
    ]
    print(f"  [S1] Command: {' '.join(cmd)}")
    result = subprocess.run(
        cmd,
        capture_output=True,
        cwd=str(WORKSPACE_ROOT),
        timeout=SESSION_TIMEOUT,
    )
    text = result.stdout.decode(errors="replace")
    err  = result.stderr.decode(errors="replace")
    if result.returncode != 0:
        print(f"  [S1] WARNING: exit code {result.returncode}")
        if err:
            print(f"  [S1] stderr: {err[:500]}")
    print(f"  [S1] Output: {text[:500]}")
    return text


# ---------------------------------------------------------------------------
# Session 2 — evaluate generated capabilities against the HW & project spec
# ---------------------------------------------------------------------------
class CapabilityParams(BaseModel):
    project_id: str
    device_name: str


@define_tool(description=(
    "List all hardware capability descriptions for a Simics DML device. "
    "Returns, for every capability domain: spec (formatted description text) "
    "and nodes (list of source node IDs). "
    "Also returns a summary with capability_status and domain count."
))
async def list_capability(params: CapabilityParams) -> dict:
    """Client-side tool that reads device storage directly (no DB required)."""
    _app_root = str(WORKSPACE_ROOT)
    if _app_root not in sys.path:
        sys.path.insert(0, _app_root)

    from app.modules.intelligence.tools.simics_device_tools.device_storage import (  # type: ignore
        get_device_storage,
    )

    storage = get_device_storage(
        project_id=params.project_id,
        device_name=params.device_name,
    )
    capabilities = storage.get_capabilities() or []
    status = storage.get_capability_status()

    result = {
        "summary": {
            "device_name":        params.device_name,
            "project_id":         params.project_id,
            "capability_status":  status,
            "domain_count":       len(capabilities),
        },
        "capabilities": capabilities,
    }
    print(f"  [Tool] list_capability: {len(capabilities)} domains, status={status}")
    return result


async def run_session_2(client: CopilotClient, iteration: int, project_id: str, device_name: str) -> tuple[str, list, dict]:
    """Compare generated capabilities to the HW spec docs and write cap_evaluation.json."""
    print(f"  [S2] Creating session …")

    attachments_list = []
    for spec_path, label in [(HW_SPEC_MD, "HW_SPEC_MD"), (PROJECT_MD, "PROJECT_MD")]:
        if spec_path.exists():
            attachments_list.append({"type": "file", "path": str(spec_path)})
        else:
            print(f"  [S2] WARNING: {label} not found at {spec_path}")

    session = await client.create_session(
        on_permission_request=PermissionHandler.approve_all,
        working_directory=str(WORKSPACE_ROOT),
        model="claude-sonnet-4.6",
        tools=[list_capability],
        system_message={
            "mode": "replace",
            "content": (
                "You are a hardware capability documentation evaluator and quality scorer. "
                "You assess the accuracy and coverage of LLM-generated hardware "
                "capability descriptions against authoritative hardware specifications. "
                "Your evaluation covers: per-domain accuracy and coverage, "
                "device-level domain completeness, Simics implementation requirements "
                "coverage, FSM state/transition correctness, code map accuracy, "
                "and embedded source code snippet correctness. "
                "In addition to reporting every discrepancy as structured JSON, you assign "
                "numeric quality scores (0–100) to each capability domain and to the overall "
                "domain categorisation, using the HW-SIM and DOC-QUAL rubrics provided. "
                "You write a single JSON object containing both an 'issues' list and a "
                "'scores' object to the evaluation file."
            ),
        },
    )
    try:
        prompt = (
            "You have been given two specification files plus access to a tool:\n\n"
            f"1. **Register-level hardware specification (Markdown)** — {HW_SPEC_MD}\n"
            f"   Describes every register, bit-field, side-effect, signal, and timing "
            f"behaviour of the {device_name} device at the register-programming level.\n\n"
            f"2. **Device-level feature / architecture overview (Markdown)** — {PROJECT_MD}\n"
            f"   Describes the device's high-level capabilities, hardware features, "
            f"design intent, FSM behaviour (section 5), signal interfaces, expected driver "
            f"interaction patterns (section 6), and — critically — the complete set of "
            f"**Simics Implementation Requirements** (section 7: FUNC-*, REG-*, INTF-*, "
            f"BEHAV-*, FSM-*, SIM-*) that the DML model must satisfy.\n\n"
            f"3. **Generated capability data** — call the `list_capability` tool with "
            f"   device_name=\"{device_name}\" and project_id=\"{project_id}\" to retrieve "
            f"   the LLM-generated capability descriptions produced by `analyze_capability_tool`.\n"
            f"   For every capability domain the tool returns:\n"
            f"     - `spec`:  the formatted description text (## Overview, ## Hardware Feature\n"
            f"       Description, ## Output Signal Behavior, ## Code Map, and optionally\n"
            f"       ## Critical Source Code sections)\n"
            f"     - `nodes`: list of Neo4j source node IDs used to build the description\n"
            f"   The response also contains a `summary` with domain count and status.\n\n"
            "---\n\n"
            "## Scoring Rubrics\n\n"
            "Apply the two rubric sets below in **Part G** to produce numeric scores.\n\n"
            "### HW-SIM Rubrics — Hardware Simulation Expert perspective (40 % of composite)\n"
            "Score each sub-dimension 0 / 25 / 50 / 75 / 100; average them for hw_sim_score.\n\n"
            "| Sub-dimension | 100 | 75 | 50 | 25 | 0 |\n"
            "|---|---|---|---|---|---|\n"
            "| **Register/field accuracy** | All names, offsets, encodings, semantics correct |"
            " Minor naming inconsistency; semantics correct |"
            " Some wrong encodings or field names |"
            " Multiple factual errors | Fundamental inaccuracies |\n"
            "| **FSM accuracy** *(set null if device has no FSM)* |"
            " All states, transitions, entry-actions, trigger conditions correct |"
            " Missing 1–2 minor transitions |"
            " Missing key states or wrong trigger conditions |"
            " Significant inaccuracies | Completely wrong or absent when required |\n"
            "| **Signal behavior accuracy** |"
            " All output signals with correct assert/deassert/persistence |"
            " Minor gaps | Missing signals or wrong conditions |"
            " Major errors | Completely missing or wrong |\n"
            "| **Simics Impl. Requirements** |"
            " All FUNC/REG/INTF/BEHAV/FSM/SIM requirements addressed |"
            " Most covered; 1–2 minor gaps |"
            " Several missing or only partial | Most absent | Completely ignored |\n"
            "| **Code map accuracy** |"
            " All key files listed with correct roles |"
            " Minor role inaccuracies; all key files present |"
            " Missing 1–2 files or inaccurate roles |"
            " Significant gaps | Missing or fundamentally wrong |\n\n"
            "### DOC-QUAL Rubrics — Feature Documentation Expert perspective (60 % of composite)\n"
            "Score each sub-dimension 0 / 25 / 50 / 75 / 100; average them for doc_quality_score.\n\n"
            "| Sub-dimension | 100 | 75 | 50 | 25 | 0 |\n"
            "|---|---|---|---|---|---|\n"
            "| **Coverage completeness** |"
            " All features, sub-features, edge cases described |"
            " All major features; minor sub-features missing |"
            " Some significant features missing |"
            " Major features absent | No meaningful coverage |\n"
            "| **Description clarity** |"
            " Precise, unambiguous technical language |"
            " Mostly clear; minor vagueness |"
            " Some vague sections | Frequently vague | Incomprehensible |\n"
            "| **Structural completeness** |"
            " All sections present and substantive (Overview, HW Feature, Signal Behavior, Code Map) |"
            " All present; one thin/brief |"
            " A required section missing or placeholder |"
            " Multiple sections missing | Only 1 or no sections |\n"
            "| **HW-SW interaction** |"
            " Driver patterns clearly documented with expected sequences |"
            " Basic interaction described |"
            " Minimal interaction documentation |"
            " Very sparse | No SW interaction described |\n\n"
            "### Domain Categorization Rubric (device-level DOC-QUAL score)\n"
            "- **100** — Perfect cohesion and granularity; clear hyphenated naming; no misplaced features\n"
            "- **75** — Minor grouping imperfections; mostly clear domain boundaries\n"
            "- **50** — Some features in wrong domains, or granularity too coarse/fine\n"
            "- **25** — Poor grouping; several features misplaced or domains conflated\n"
            "- **0** — Arbitrary or meaningless grouping\n\n"
            "### Composite score formula\n"
            "- Per-capability: `composite_score = 0.4 × hw_sim_score + 0.6 × doc_quality_score`\n"
            "- Total composite: `total_composite = 0.15 × domain_categorization_score + 0.85 × mean(per_capability_composites)`\n"
            "- Grade: A 90–100 · B 80–89 · C 70–79 · D 60–69 · F < 60\n\n"
            "---\n\n"
            "## Evaluation dimensions\n\n"
            "Apply **two independent dimensions** for every item:\n\n"
            "### Accuracy\n"
            "Does the generated text correctly describe what the specification says?\n"
            "Accuracy issues:\n"
            "  - Factually wrong statements (wrong signal name, wrong trigger condition,\n"
            "    reversed FSM transitions, wrong counter direction, wrong encoding)\n"
            "  - Hallucinated hardware behaviour not present in either spec\n"
            "  - Incorrect register/field names or semantics\n"
            "  - Wrong domain grouping (unrelated features merged; tightly-coupled\n"
            "    features split into separate domains)\n"
            "  - Source code snippet that does not implement what the description claims\n\n"
            "### Coverage\n"
            "Does the generated text mention every feature both specs describe?\n"
            "Coverage issues:\n"
            "  - Missing capability domains (entire hardware feature absent)\n"
            "  - Missing sub-features within a domain (a register, field, signal,\n"
            "    FSM state, driver flow, or timing constraint not described)\n"
            "  - Description too vague or too brief to convey the hardware behaviour\n"
            "  - Missing signal_behavior entry for an output signal documented in the spec\n"
            "  - Missing or incomplete hardware-software interaction flow\n"
            "  - Missing state machine / FSM description when the spec documents one\n"
            "  - Missing clock/timing simulation description when relevant\n"
            "  - Missing Simics Implementation Requirements from PROJECT_MD\n"
            "  - Missing code_map entry for a source file that clearly implements the domain\n"
            "  - Missing or incomplete critical source code snippets\n\n"
            "---\n\n"
            "## Tasks\n\n"
            "### Part A — Per-domain accuracy and coverage\n"
            "For every capability domain returned by the tool:\n"
            "  1. Read its `spec` text (overview, hw_feature, signal_behavior, code_map,\n"
            "     and Critical Source Code sections).\n"
            "  2. From both spec documents, enumerate every feature the domain should cover.\n"
            "  3. Report one issue entry per accuracy violation and per coverage gap.\n\n"
            "### Part B — Device-level domain completeness\n"
            "  1. From both spec documents, derive the complete set of distinct capability\n"
            "     domains the device implements (e.g. countdown-timer, interrupt/reset\n"
            "     generation, write-protection, integration-test-mode, identification).\n"
            "  2. Compare against the domains returned by the tool.\n"
            "  3. Report missing domains and spurious domains.\n"
            "  Use `domain: \"_device_level\"` and `field: \"domain_completeness\"` for these.\n\n"
            f"### Part C — Simics Implementation Requirements coverage (from {PROJECT_MD.name})\n"
            f"  1. Open `{PROJECT_MD}` and enumerate every requirement listed under\n"
            "     'Simics Implementation Requirements' (sections 7.1–7.6: FUNC-*, REG-*,\n"
            "     INTF-*, BEHAV-*, FSM-*, SIM-*).\n"
            "  2. For each requirement, determine which capability domain should satisfy it.\n"
            "  3. Check whether the domain's spec text addresses that requirement.\n"
            "  4. Report one issue per requirement that is absent or only partially covered.\n"
            "  Use `field: \"impl_requirement\"` and quote the requirement ID (e.g. 'FUNC-003')\n"
            "  in the `expected` field.\n\n"
            "### Part D — FSM accuracy and completeness\n"
            "  For every capability domain whose description mentions a state machine or FSM:\n"
            "  1. Extract the states and transitions from the generated description.\n"
            f"  2. Compare against the FSM documented in `{PROJECT_MD}` (section 5 + FSM\n"
            "     requirements in section 7.5) and verified by `{HW_SPEC_MD.name}`.\n"
            "  3. Report every:\n"
            "     - Missing state (state present in the spec FSM but absent in the description)\n"
            "     - Spurious state (state described but not in the spec)\n"
            "     - Wrong transition (wrong trigger condition, wrong source/target state)\n"
            "     - Missing transition (transition in spec but not described)\n"
            "     - Missing entry action (signal assertion, event post, counter load)\n"
            "  Use `field: \"fsm\"` for these issues.\n\n"
            "### Part E — Code map correctness\n"
            "  For every capability domain:\n"
            "  1. Read the `## Code Map` section of the domain's spec.\n"
            "  2. For each file listed, evaluate whether the stated role is accurate and\n"
            "     complete given what the spec documents about that domain.\n"
            "  3. Report:\n"
            "     - Files listed with an incorrect or misleading role description.\n"
            "     - Source files that implement the domain but are absent from the code map\n"
            "       (infer from the Critical Source Code section or hw_feature descriptions).\n"
            "  Use `field: \"code_map\"` for these issues.\n\n"
            "### Part F — Critical source code accuracy\n"
            "  For every capability domain that contains a `## Critical Source Code` section:\n"
            "  1. Read each code snippet and its prefix comment (`// <file>: <function>`).\n"
            "  2. Verify that the snippet faithfully implements the behaviour described in\n"
            "     the surrounding prose (overview / hw_feature / signal_behavior).\n"
            "  3. Report every:\n"
            "     - Snippet that contradicts the behavioural description (accuracy).\n"
            "     - Key callback / FSM / signal logic that is absent from the snippets but\n"
            "       is documented in the spec and clearly critical to understanding the\n"
            "       capability (coverage).\n"
            "     - Wrong function name or file path in the prefix comment.\n"
            "  Use `field: \"code_snippets\"` for these issues.\n\n"
            "### Part G — Scoring\n"
            "After completing Parts A–F:\n"
            "  1. For **each capability domain**, assign:\n"
            "     - `hw_sim_score` (0–100): average of the five HW-SIM sub-dimension scores\n"
            "     - `doc_quality_score` (0–100): average of the four DOC-QUAL sub-dimension scores\n"
            "     - `composite_score`: `0.4 × hw_sim_score + 0.6 × doc_quality_score`\n"
            "     - `breakdown` object with one key per sub-field:\n"
            "       overview, hw_feature, signal_behavior, fsm (null if N/A),\n"
            "       code_map, code_snippets (null if N/A), impl_requirements\n"
            "       Each value is 0–100 (a DOC-QUAL score for that specific section).\n"
            "     - `rationale`: one sentence explaining the score\n"
            "  2. For **domain categorization** (device-level), assign:\n"
            "     - `score` (0–100) using the Domain Categorization Rubric\n"
            "     - `rationale`: one sentence\n"
            "  3. Compute **total** scores:\n"
            "     - `hw_sim_score`: mean of all per-capability hw_sim_scores\n"
            "     - `doc_quality_score`: mean of all per-capability doc_quality_scores\n"
            "     - `composite_score`: `0.15 × domain_categorization.score + 0.85 × mean(per_capability_composites)`\n"
            "     - `grade`: A/B/C/D/F per the grade scale\n"
            "     - `rationale`: one sentence\n\n"
            "---\n\n"
            "## Output format\n"
            f"Write the complete evaluation to **{EVAL_FILE}** as a **JSON object** (not an array).\n"
            "The object must have exactly two top-level keys:\n\n"
            "### `issues` (array)\n"
            "Each element must have exactly these fields:\n"
            "  - `domain`     (string) — capability domain name, or \"_device_level\"\n"
            "  - `field`      (string) — \"overview\" | \"hw_feature\" | \"signal_behavior\" |\n"
            "                 \"code_map\" | \"code_snippets\" | \"fsm\" | \"impl_requirement\" |\n"
            "                 \"domain_completeness\" | \"general\"\n"
            "  - `dimension`  (string) — \"accuracy\" | \"coverage\"\n"
            "  - `severity`   (string) — \"critical\" | \"major\" | \"minor\"\n"
            "  - `expected`   (string) — what the spec says should be present or described\n"
            "                 (include requirement ID for Part C, e.g. 'FUNC-003: ...')\n"
            "  - `actual`     (string) — what the generated output currently says\n"
            "                 (quote the relevant fragment, or \"missing\" if absent)\n"
            "  - `issue`      (string) — one concise sentence describing the problem\n\n"
            "If there are no issues at all, set `\"issues\": []`.\n\n"
            "### `scores` (object)\n"
            "```json\n"
            "{\n"
            "  \"domain_categorization\": { \"score\": 0-100, \"rationale\": \"...\" },\n"
            "  \"capabilities\": {\n"
            "    \"<domain_name>\": {\n"
            "      \"hw_sim_score\": 0-100,\n"
            "      \"doc_quality_score\": 0-100,\n"
            "      \"composite_score\": 0-100,\n"
            "      \"breakdown\": {\n"
            "        \"overview\": 0-100, \"hw_feature\": 0-100, \"signal_behavior\": 0-100,\n"
            "        \"fsm\": null, \"code_map\": 0-100, \"code_snippets\": null,\n"
            "        \"impl_requirements\": 0-100\n"
            "      },\n"
            "      \"rationale\": \"...\"\n"
            "    }\n"
            "  },\n"
            "  \"total\": {\n"
            "    \"hw_sim_score\": 0-100, \"doc_quality_score\": 0-100,\n"
            "    \"composite_score\": 0-100, \"grade\": \"A|B|C|D|F\",\n"
            "    \"rationale\": \"...\"\n"
            "  }\n"
            "}\n"
            "```\n\n"
            "Rules:\n"
            "  - Every issue must be traceable to explicit text in one of the two spec docs.\n"
            "  - One JSON entry per distinct problem; do not merge unrelated issues.\n\n"
            "## Workflow\n\n"
            "**Step 1 — Per-domain evaluation (print to console)**\n"
            "For each domain, print a short block:\n\n"
            "```\n"
            "### <domain_name>\n"
            "- overview:          <PASS | issues found>\n"
            "- hw_feature:        <PASS | issues found>\n"
            "- signal_behavior:   <PASS | issues found>\n"
            "- fsm:               <PASS | N/A | issues found>\n"
            "- code_map:          <PASS | issues found>\n"
            "- code_snippets:     <PASS | N/A | issues found>\n"
            "- impl_requirements: <PASS | issues found>\n"
            "```\n\n"
            "**Step 2 — Enumerate all issues (Parts A–F)**\n"
            "Collect every accuracy/coverage issue across all domains.\n\n"
            "**Step 3 — Compute scores (Part G)**\n"
            "Apply the HW-SIM and DOC-QUAL rubrics to assign per-domain and device-level scores,\n"
            "then compute composite totals and grade.\n\n"
            "**Step 4 — Write JSON object to file**\n"
            f"Write the complete JSON object (with both `issues` and `scores` keys) to `{EVAL_FILE}`.\n"
            "Include every issue and every score. Do NOT omit issues to keep the list short."
        )

        print(f"  [S2] Sending prompt …")
        event = await session.send_and_wait(
            prompt,
            attachments=attachments_list or None,
            timeout=SESSION_TIMEOUT,
        )
        text = _event_text(event)
        print(f"  [S2] ── Full agent response ({'%d chars' % len(text)}) ──────────────")
        print(text if text else "(empty)")
        print(f"  [S2] ────────────────────────────────────────────────────────────────")

        issues: list = []
        scores: dict = {}
        if EVAL_FILE.exists():
            mtime = EVAL_FILE.stat().st_mtime
            raw = EVAL_FILE.read_text(encoding="utf-8").strip()
            print(f"  [S2] {EVAL_FILE.name} exists (mtime={mtime:.0f}, {len(raw)} chars)")
            print(f"  [S2] ── Raw eval file content ────────────────────────────────────")
            print(raw[:2000] + (" …(truncated)" if len(raw) > 2000 else ""))
            print(f"  [S2] ──────────────────────────────────────────────────────────────")
            try:
                if raw.startswith("```"):
                    lines = raw.splitlines()
                    raw = "\n".join(l for l in lines if not l.startswith("```"))
                parsed = json.loads(raw)
                # New format: {"issues": [...], "scores": {...}}
                if isinstance(parsed, dict) and "issues" in parsed:
                    issues = parsed["issues"]
                    scores = parsed.get("scores", {})
                    if not isinstance(issues, list):
                        print(f"  [S2] WARNING: 'issues' key is not a list — resetting")
                        issues = []
                # Legacy fallback: flat array
                elif isinstance(parsed, list):
                    print(f"  [S2] NOTE: legacy flat-array format detected")
                    issues = parsed
                else:
                    print(f"  [S2] WARNING: unexpected JSON structure (type={type(parsed).__name__})")
                print(f"  [S2] Issues found: {len(issues)}")
                for i, issue in enumerate(issues[:10]):
                    print(f"  [S2]   [{i}] {json.dumps(issue, ensure_ascii=False)[:200]}")
                if len(issues) > 10:
                    print(f"  [S2]   … ({len(issues) - 10} more issues not shown)")
                if scores:
                    total = scores.get("total", {})
                    print(
                        f"  [S2] Score — composite: {total.get('composite_score', 'N/A')} "
                        f"grade: {total.get('grade', 'N/A')} "
                        f"(hw_sim={total.get('hw_sim_score', 'N/A')} "
                        f"doc_qual={total.get('doc_quality_score', 'N/A')})"
                    )
            except Exception as exc:
                print(f"  [S2] WARNING: could not parse {EVAL_FILE}: {exc}")
        else:
            print(f"  [S2] WARNING: {EVAL_FILE} was not written by the agent.")

        return text, issues, scores
    finally:
        await session.destroy()


# ---------------------------------------------------------------------------
# Session 3 — refine analyze_capability_tool.py generically
# ---------------------------------------------------------------------------
async def run_session_3(client: CopilotClient, iteration: int) -> str:
    """Read cap_evaluation.json and improve the tool prompts/logic generically."""
    print(f"  [S3] Creating session …")
    session = await client.create_session(
        on_permission_request=PermissionHandler.approve_all,
        working_directory=str(WORKSPACE_ROOT),
        model="claude-sonnet-4.6",
        system_message={
            "mode": "replace",
            "content": (
                "You are a code improvement agent specialising in LLM prompt "
                "engineering and Python. You improve the quality of LLM-generated "
                "hardware capability descriptions by refining the prompts and "
                "analysis logic in the tool, without adding any device-specific code."
            ),
        },
    )
    try:
        prompt = (
            "## Context\n\n"
            f"The file `{EVAL_FILE}` contains a JSON object with two keys: "
            "`issues` (an array of quality issues) and `scores` (a dict of quality scores). "
            "The issues were found in the output of `analyze_capability_tool.py` when compared "
            "against real hardware device specification documents. "
            "Each issue in the `issues` array shows what the LLM generated vs. what the hardware spec says.\n\n"
            f"The tool implementation is at `{TOOL_FILE}`.\n\n"
            "## Your task\n\n"
            "**Step 1 — Read both files in full before doing anything else.**\n"
            f"  - Read `{EVAL_FILE}` to understand what issues exist (look at the `issues` array).\n"
            f"  - Read `{TOOL_FILE}` completely so you understand the exact current "
            "source, including how prompt strings are constructed (concatenated Python "
            "string literals and f-strings, NOT simple single-line strings).\n\n"
            "**Step 2 — Identify root causes.**\n"
            "Find patterns in the issues that point to systematic gaps in the LLM prompt "
            "instructions, domain categorisation logic, or evidence gathering.\n\n"
            "**Step 3 — Edit the tool file in place.**\n"
            "Use your file-editing tools to apply the minimum changes needed.\n"
            "Because the prompts are built from concatenated string literals you MUST:\n"
            "  a. Identify the exact variable, constant, or inline string expression "
            "     that contains the text you want to improve.\n"
            "  b. Use a replace-in-file edit that matches the surrounding code context "
            "     (at least 3 lines before and after the target).\n"
            "  c. Never attempt to match a prompt fragment that spans multiple "
            "     concatenated string literals as a single search string.\n\n"
            "Improvements may include:\n"
            "  - Clarifying or expanding prompt instructions for overview, hw_feature, "
            "    signal_behavior, or code_map sections.\n"
            "  - Improving the domain categorisation prompt to produce better groupings.\n"
            "  - Adding guidance about FSM description, driver flows, or timing simulation.\n"
            "  - Improving signal_behavior extraction guidance.\n"
            "  - Fixing any logic issues in how nodes are gathered, chunked, or synthesised.\n\n"
            "## Hard constraints\n\n"
            "- **Do NOT** add any device-specific logic, domain-specific rules, or "
            "device-name-specific branches (e.g. nothing about 'wdt', 'watchdog', 'WDOG*'). "
            "All changes must be generic improvements that benefit any DML device.\n"
            "- Do NOT change the public API (`arun`, `run` method signatures or return format).\n"
            "- Do NOT change any non-prompt Python logic unless there is a clear bug.\n"
            "- Keep all existing comments and docstrings; update them if changes require it.\n"
            "- Make the minimum changes necessary to fix the identified root causes.\n"
            "- **Keep prompts concise and efficient**: remove redundant instructions, "
            "prefer shorter directive sentences over verbose paragraphs. Every word "
            "should earn its place by narrowing the output space or improving precision.\n\n"
            "## Documentation\n\n"
            f"After saving the tool file, **append** a Markdown section to `{REFINEMENT_LOG}` "
            f"(create the file if it does not exist). The section must start with:\n\n"
            f"```\n## Iteration {iteration} — <one-line title>\n```\n\n"
            "and must contain:\n"
            "  - **Root causes identified** — bullet list of systematic prompt/logic gaps.\n"
            "  - **Changes made** — for each change: function/constant edited, what changed, "
            "and why it addresses the root cause.\n"
            "  - **Issues addressed** — list of `domain / field / dimension` triples "
            "from the evaluation file that this iteration targeted.\n"
            "  - **Expected improvement** — one sentence on what should improve next run.\n\n"
            "When done, confirm both the tool file and the log file were saved successfully."
        )
        print(f"  [S3] Sending prompt …")
        event = await session.send_and_wait(
            prompt,
            attachments=[
                {"type": "file", "path": str(EVAL_FILE)},
                {"type": "file", "path": str(TOOL_FILE)},
            ],
            timeout=SESSION_TIMEOUT,
        )
        text = _event_text(event)
        print(f"  [S3] ── Full agent response ({'%d chars' % len(text)}) ──────────────")
        print(text if text else "(empty)")
        print(f"  [S3] ────────────────────────────────────────────────────────────────")

        print(f"\n  [S3] ── Refinement report (iteration {iteration}) ───────────────────")
        import subprocess as _sp
        diff = _sp.run(
            ["git", "-C", str(WORKSPACE_ROOT), "diff", "--stat", "HEAD", "--", str(TOOL_FILE)],
            capture_output=True, text=True,
        )
        if diff.stdout.strip():
            print("  Changed files (git diff --stat):")
            for line in diff.stdout.strip().splitlines():
                print(f"    {line}")
        else:
            print("  No staged/unstaged changes detected in tool file yet.")

        diff_full = _sp.run(
            ["git", "-C", str(WORKSPACE_ROOT), "diff", "HEAD", "--", str(TOOL_FILE)],
            capture_output=True, text=True,
        )
        if diff_full.stdout.strip():
            diff_lines = diff_full.stdout.splitlines()
            max_lines = 80
            print(f"\n  Diff preview (first {max_lines} lines):")
            for line in diff_lines[:max_lines]:
                print(f"    {line}")
            if len(diff_lines) > max_lines:
                print(f"    … ({len(diff_lines) - max_lines} more lines not shown)")
        else:
            print("  (no diff available — file may not be tracked or unchanged)")
        print(f"  [S3] ────────────────────────────────────────────────────────────────")

        return text
    finally:
        await session.destroy()


# ---------------------------------------------------------------------------
# Git commit helper
# ---------------------------------------------------------------------------
def git_commit(iteration: int) -> None:
    """Stage and commit any changes to the tool file and refinement log."""
    tool_rel = str(TOOL_FILE.relative_to(WORKSPACE_ROOT))
    log_rel  = str(REFINEMENT_LOG.relative_to(WORKSPACE_ROOT))
    msg = f"refine: generic analyze_capability improvements (iteration {iteration})"
    try:
        subprocess.run(
            ["git", "-C", str(WORKSPACE_ROOT), "add", tool_rel, log_rel],
            check=True, capture_output=True,
        )
        result = subprocess.run(
            ["git", "-C", str(WORKSPACE_ROOT), "commit", "-m", msg],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            print(f"  [GIT] Committed: {msg}")
            print(f"        {result.stdout.strip()}")
        elif "nothing to commit" in result.stdout + result.stderr:
            print(f"  [GIT] Nothing to commit (tool file unchanged in iteration {iteration}).")
        else:
            print(f"  [GIT] git commit returned {result.returncode}:")
            print(f"        {result.stdout.strip()}")
            print(f"        {result.stderr.strip()}")
    except subprocess.CalledProcessError as exc:
        print(f"  [GIT] git add failed: {exc.stderr.decode() if exc.stderr else exc}")


# ---------------------------------------------------------------------------
# Git revert helper — discard tool-file changes without a new commit
# ---------------------------------------------------------------------------
def git_revert_tool(iteration: int) -> None:
    """Restore the tool file to HEAD (unstaged revert, no new commit)."""
    tool_rel = str(TOOL_FILE.relative_to(WORKSPACE_ROOT))
    print(f"  [GIT] ⚠ REVERTING tool file to HEAD (iteration {iteration} made no improvement)")
    try:
        result = subprocess.run(
            ["git", "-C", str(WORKSPACE_ROOT), "checkout", "HEAD", "--", tool_rel],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            print(f"  [GIT] Reverted: {tool_rel}")
        else:
            print(f"  [GIT] WARNING: git checkout HEAD failed (rc={result.returncode}):")
            print(f"        {result.stderr.strip()}")
    except Exception as exc:
        print(f"  [GIT] git revert failed: {exc}")


# ---------------------------------------------------------------------------
# Revert log helper — append a REVERTED section to the refinement log
# ---------------------------------------------------------------------------
def _log_revert(
    iteration: int,
    score_before: float,
    score_after: float,
    issues_before: list,
    issues_after: list,
) -> None:
    """Append a REVERTED iteration entry to REFINEMENT_LOG."""
    entry = (
        f"\n## Iteration {iteration} — REVERTED\n\n"
        f"- **Outcome**: tool changes reverted — score did not improve.\n"
        f"- **score_before** (pre-improvement): {score_before:.1f}\n"
        f"- **score_after**  (post-improvement): {score_after:.1f}\n"
        f"- **issues_before**: {len(issues_before)} issues\n"
        f"- **issues_after**:  {len(issues_after)} issues\n"
        f"- **Action**: `git checkout HEAD -- {TOOL_FILE.relative_to(WORKSPACE_ROOT)}`\n"
    )
    with REFINEMENT_LOG.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    print(f"  [LOG] Appended REVERTED entry to {REFINEMENT_LOG.name}")


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
async def main(project_id: str, device_name: str) -> None:
    print("=" * 70)
    print("Capability analysis refinement loop")
    print(f"  project        : {project_id}")
    print(f"  device         : {device_name}")
    print(f"  max iterations : {MAX_ITERATIONS}")
    print(f"  timeout        : {SESSION_TIMEOUT}s per session")
    print(f"  hw spec        : {HW_SPEC_MD}")
    print(f"  project spec   : {PROJECT_MD}")
    print(f"  tool file      : {TOOL_FILE}")
    print(f"  eval file      : {EVAL_FILE}")
    print(f"  refinement log : {REFINEMENT_LOG}")
    print("=" * 70)

    config = _make_config()
    client = CopilotClient(config)

    try:
        await client.start()
        print("Copilot CLI client started.\n")

        score_history: list[dict] = []

        for iteration in range(1, MAX_ITERATIONS + 1):
            print(f"\n{'=' * 60}")
            print(f"ITERATION {iteration}/{MAX_ITERATIONS}")
            print(f"{'=' * 60}")

            # --- Step 1: generate capabilities ---
            print("\n[Step 1] Running analyze_capability …")
            run_session_1(iteration, project_id, device_name)

            # --- Step 2: evaluate + score (before improvement) ---
            print("\n[Step 2] Evaluating capabilities against spec (before improvement) …")
            _, issues_before, scores_before = await run_session_2(client, iteration, project_id, device_name)
            score_before = float(
                scores_before.get("total", {}).get("composite_score", 0.0) or 0.0
            )
            grade_before = scores_before.get("total", {}).get("grade", "?")
            print(
                f"\n  Score before improvement: {score_before:.1f} "
                f"(grade {grade_before}, {len(issues_before)} issues)"
            )

            if not issues_before:
                print(
                    f"\n✓ No issues found in iteration {iteration}. "
                    "Stopping refinement loop."
                )
                score_history.append({
                    "iteration": iteration,
                    "score_before": score_before,
                    "score_after": score_before,
                    "improved": True,
                    "reverted": False,
                    "note": "converged — no issues",
                })
                break

            # Clean eval file before Step 3 so Session 3 reads a stable snapshot
            if EVAL_FILE.exists():
                eval_snapshot = EVAL_FILE.read_text(encoding="utf-8")
            else:
                eval_snapshot = ""

            # --- Step 3: improve tool ---
            print("\n[Step 3] Refining analyze_capability_tool.py …")
            await run_session_3(client, iteration)

            # --- Step 4: re-generate capabilities ---
            print("\n[Step 4] Re-running analyze_capability after improvement …")
            run_session_1(iteration, project_id, device_name)

            # Clean eval file so Session 5 writes a fresh evaluation
            if EVAL_FILE.exists():
                EVAL_FILE.unlink()
                print(f"  [Cleanup] Removed stale {EVAL_FILE.name} before re-evaluation.")

            # --- Step 5: re-evaluate + score (after improvement) ---
            print("\n[Step 5] Re-evaluating capabilities against spec (after improvement) …")
            _, issues_after, scores_after = await run_session_2(client, iteration, project_id, device_name)
            score_after = float(
                scores_after.get("total", {}).get("composite_score", 0.0) or 0.0
            )
            grade_after = scores_after.get("total", {}).get("grade", "?")
            print(
                f"\n  Score after improvement:  {score_after:.1f} "
                f"(grade {grade_after}, {len(issues_after)} issues)"
            )

            # --- Step 6: compare scores and commit or revert ---
            improved = score_after > score_before
            if improved:
                print(
                    f"\n  ✓ Score improved {score_before:.1f} → {score_after:.1f}. "
                    "Committing changes."
                )
                git_commit(iteration)
                score_history.append({
                    "iteration": iteration,
                    "score_before": score_before,
                    "score_after": score_after,
                    "improved": True,
                    "reverted": False,
                })
            else:
                print(
                    f"\n  ✗ Score did not improve ({score_before:.1f} → {score_after:.1f}). "
                    "Reverting tool changes."
                )
                git_revert_tool(iteration)
                _log_revert(iteration, score_before, score_after, issues_before, issues_after)
                score_history.append({
                    "iteration": iteration,
                    "score_before": score_before,
                    "score_after": score_after,
                    "improved": False,
                    "reverted": True,
                })

            # Clean up eval file for next iteration
            if EVAL_FILE.exists():
                EVAL_FILE.unlink()
                print(f"\n[Cleanup] Removed {EVAL_FILE.name} for next iteration.")

            if not issues_after:
                print(
                    f"\n✓ No issues remaining after iteration {iteration}. "
                    "Stopping refinement loop."
                )
                break

        # --- Print score history summary ---
        print(f"\n{'=' * 60}")
        print("SCORE HISTORY")
        print(f"{'=' * 60}")
        print(f"  {'Iter':>4}  {'Before':>7}  {'After':>7}  {'Δ':>6}  {'Result'}")
        print(f"  {'-'*4}  {'-'*7}  {'-'*7}  {'-'*6}  {'-'*10}")
        for entry in score_history:
            delta = entry['score_after'] - entry['score_before']
            result = "improved" if entry['improved'] else ("reverted" if entry['reverted'] else "converged")
            print(
                f"  {entry['iteration']:>4}  "
                f"{entry['score_before']:>7.1f}  "
                f"{entry['score_after']:>7.1f}  "
                f"{delta:>+6.1f}  {result}"
            )
        print(f"\nReached end of refinement loop ({MAX_ITERATIONS} max iterations). Done.")

    finally:
        print("\nStopping Copilot CLI client …")
        await client.stop()
        print("Done.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Iterative capability-description quality improvement loop."
    )
    parser.add_argument(
        "--hw-spec-md",
        type=Path,
        default=None,
        help="Path to register-level hardware spec markdown (default: built-in HW_SPEC_MD)",
    )
    parser.add_argument(
        "--project-md",
        type=Path,
        default=None,
        help="Path to device-level feature/architecture markdown (default: built-in PROJECT_MD)",
    )
    parser.add_argument(
        "--project-id",
        required=True,
        help="Potpie project ID to analyse (e.g. 1dbfb3a5-e81a-3db0-e723-395a26d92175)",
    )
    parser.add_argument(
        "--device-name",
        required=True,
        help="DML device name (case-insensitive partial match, e.g. wdt)",
    )
    parser.add_argument(
        "--session-timeout",
        type=float,
        default=None,
        help="Seconds to wait per session (default: 1200)",
    )
    parser.add_argument(
        "--max-iterations",
        type=int,
        default=None,
        help="Maximum refinement iterations (default: 3)",
    )
    args = parser.parse_args()
    if args.hw_spec_md is not None:
        HW_SPEC_MD = args.hw_spec_md
    if args.project_md is not None:
        PROJECT_MD = args.project_md
    if args.session_timeout is not None:
        SESSION_TIMEOUT = args.session_timeout
    if args.max_iterations is not None:
        MAX_ITERATIONS = args.max_iterations
    asyncio.run(main(project_id=args.project_id, device_name=args.device_name))
