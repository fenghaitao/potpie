#!/usr/bin/env python3
"""refine_register_analysis.py — Iterative register side-effect quality improvement loop.

Runs up to MAX_ITERATIONS of a three-session pipeline:

  Session 1  — Copilot agent runs analyze_register_side_effect on the wdt device
               in the specified project and waits for full completion.

  Session 2  — Copilot agent compares the device-storage results against the
               hardware spec XML and writes all discrepancies to reg_evaluation.json.

  Session 3  — Copilot agent reads reg_evaluation.json and applies generic
               (non-device-specific) improvements to analyze_register_side_effect_tool.py.

After session 3, the tool file changes are committed with git.
The loop stops early if session 2 reports no issues.

Usage
-----
    # Required arguments: --project-id and --device-name

    # Basic (copilot CLI auto-discovered from COPILOT_CLI_PATH env or SDK bundle):
    python scripts/refine_register_analysis.py --project-id <project-id> --device-name <device-name>

    # Override CLI path:
    COPILOT_CLI_PATH=/path/to/copilot python scripts/refine_register_analysis.py --project-id <project-id> --device-name <device-name>

Environment variables
---------------------
    COPILOT_CLI_PATH   — absolute path to the Copilot CLI binary (optional)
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
# Paths — adjust if workspace moves
# ---------------------------------------------------------------------------
WORKSPACE_ROOT = Path(__file__).resolve().parent.parent.parent.parent
POTPIE_ROOT = Path(__file__).resolve().parent.parent

HW_SPEC_MD = Path(
    "/nfs/site/disks/ssm_lwang85_001/vp_dev/vp1/.github/skills/autodml"
    "/example-device-specs/wdt/wdt_en.md"
)
TOOL_FILE = (
    POTPIE_ROOT
    / "app/modules/intelligence/tools/simics_device_tools/analyze_register_side_effect_tool.py"
)
EVAL_FILE = WORKSPACE_ROOT / "reg_evaluation.json"
REFINEMENT_LOG = WORKSPACE_ROOT / "refinement_log.md"

# ---------------------------------------------------------------------------
# Tuning knobs (env-overridable)
# ---------------------------------------------------------------------------
SESSION_TIMEOUT: float = float(os.environ.get("SESSION_TIMEOUT", "1200"))
MAX_ITERATIONS:  int   = int(os.environ.get("MAX_ITERATIONS", "3"))

# ---------------------------------------------------------------------------
# Copilot SDK import  (prefer the repo checkout, fall back to installed pkg)
# ---------------------------------------------------------------------------
_SDK_REPO = Path("/nfs/site/disks/ssm_lwang85_002/AI/copilot-sdk/python")
if _SDK_REPO.exists() and str(_SDK_REPO) not in sys.path:
    sys.path.insert(0, str(_SDK_REPO))

from copilot import CopilotClient, SubprocessConfig, define_tool      # type: ignore
from copilot.session import PermissionHandler          # type: ignore


# ---------------------------------------------------------------------------
# Helper — build SubprocessConfig
# ---------------------------------------------------------------------------
def _make_config() -> SubprocessConfig | None:
    cli_path = os.environ.get("COPILOT_CLI_PATH")
    cfg = SubprocessConfig(
        log_level="debug",
        cli_args=["--log-dir", "./copilot_logs"],
    )
    if cli_path:
        cfg.cli_path = cli_path
    return cfg   # let SDK auto-discover its bundled binary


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
# Session 1 — run analyze_register_side_effect
# ---------------------------------------------------------------------------
def run_session_1(iteration: int, project_id: str, device_name: str) -> str:
    """Run analyze_register_side_effect via pydantic-deep CLI subprocess (synchronous)."""
    print(f"  [S1] Launching pydantic-deep subprocess …")
    cmd = [
        str(WORKSPACE_ROOT / ".venv" / "bin" / "pydantic-deep"),
        "run",
        f"delegate to analyze_register_side_effect tool to refreshly analyze the side-effects of all registers in {device_name} simics device",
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
    # print(
    #     f"  [S1] Output {result.stdout}"
    # )
    return text


# ---------------------------------------------------------------------------
# Session 2 — evaluate generated side-effects against the HW spec
# ---------------------------------------------------------------------------
class RegisterSideEffectParams(BaseModel):
    project_id: str
    device_name: str

@define_tool(description=(
    "List all register side-effects for a Simics DML device, grouped by bank. "
    "Returns write_side_effect, read_side_effect, and capability_keyword for every "
    "analysed register, plus a summary with status counts."
))
async def list_register_side_effect(params: RegisterSideEffectParams) -> dict:
    """Client-side tool that reads device storage directly (no DB required)."""
    _app_root = str(WORKSPACE_ROOT)
    if _app_root not in sys.path:
        sys.path.insert(0, _app_root)

    from app.modules.intelligence.tools.simics_device_tools.device_storage import (  # type: ignore
        get_device_storage,
    )
    from app.modules.intelligence.tools.simics_device_tools.list_simics_device_feature import (  # type: ignore
        _build_register_section,
    )

    storage = get_device_storage(
        project_id=params.project_id,
        device_name=params.device_name,
    )
    result = _build_register_section(storage)
    # print(f"  [Tool] list_register_side_effect result: {result}")
    return result

async def run_session_2(client: CopilotClient, iteration: int, project_id: str, device_name: str) -> tuple[str, list]:
    """Compare device-storage results to the HW spec document and write reg_evaluation.json."""
    print(f"  [S2] Creating session …")

    attachments_list = []
    if HW_SPEC_MD.exists():
        attachments_list.append({"type": "file", "path": str(HW_SPEC_MD)})
    else:
        print(f"  [S2] WARNING: HW spec MD not found at {HW_SPEC_MD}")

    session = await client.create_session(
        on_permission_request=PermissionHandler.approve_all,
        working_directory=str(WORKSPACE_ROOT),
        model="claude-sonnet-4.6",
        tools=[list_register_side_effect],
        system_message={
            "mode": "replace",
            "content": (
                "You are a hardware register documentation evaluator.  "
                "You assess the accuracy and coverage of LLM-generated register "
                "side-effect descriptions against authoritative hardware specifications "
                "and report every discrepancy as structured JSON."
            ),
        },
    )
    try:
        prompt = (
            "You have been given one file plus access to a tool:\n\n"
            f"1. **Hardware specification document (Markdown)** — {HW_SPEC_MD}\n"
            f"   The full hardware design specification for the {device_name} device.  "
            f"   This is the primary authoritative source describing module-level functionality, "
            f"   signal interfaces, timing behaviour, counter operation, interrupt/reset generation "
            f"   logic, lock semantics, and the complete set of hardware capabilities the device "
            f"   exposes to software.  The Simics DML model was developed to implement what this "
            f"   document specifies.\n\n"
            f"2. **Register side-effect data** — call the `list_register_side_effect` tool with "
            f"   device_name=\"{device_name}\" and project_id=\"{project_id}\" to retrieve the "
            f"   LLM-generated analysis produced by `analyze_register_side_effect_tool`.  "
            f"   It returns, for every active register grouped by bank:\n"
            f"     - `write_side_effect`  — what happens when software writes the register\n"
            f"     - `read_side_effect`   — what software reads and any read side-effects\n"
            f"     - `capability_keyword` — 2-5 hardware concept names for that register\n"
            f"   The response also contains a top-level `summary` dict with status counts.\n\n"
            "---\n\n"
            "## Evaluation dimensions\n\n"
            "For every item you evaluate, apply **two independent dimensions**:\n\n"
            "### Accuracy\n"
            "Does the generated text correctly describe what the specification says?\n"
            "Accuracy issues include:\n"
            "  - Factually wrong statements (e.g. wrong trigger condition, wrong signal name,\n"
            "    wrong counter direction, reversed interrupt/reset logic)\n"
            "  - Hallucinated behaviour not present in the spec\n"
            "  - Incorrect field semantics or bit-level descriptions\n"
            "  - Wrong or misleading keywords that do not match the hardware concept\n\n"
            "### Coverage\n"
            "Does the generated text mention every feature the specification describes?\n"
            "Coverage issues include:\n"
            "  - Missing side-effects that the spec explicitly documents (e.g. interrupt\n"
            "    assertion/de-assertion, reset signal generation, counter reload, lock\n"
            "    enforcement, clear-on-write, masking behaviour, read-clears a sticky bit)\n"
            "  - Missing field descriptions when the spec defines multiple named fields\n"
            "    with independent behaviour\n"
            "  - Description too vague to convey the register's actual role\n"
            "  - Missing hardware capabilities in `capability_keywords` that the spec lists\n\n"
            "---\n\n"
            "## Tasks\n\n"
            "### Part A — Per-register accuracy and coverage\n"
            "For every register present in the storage JSON:\n"
            "  1. Read its `write_effect`, `read_effect`, and `keywords`.\n"
            "  2. From the hardware spec document, enumerate every feature "
            "the register implements (fields, callbacks, side-effects, signals, conditions).\n"
            "  3. Report one issue entry for each accuracy violation and each coverage gap "
            "you can ground in the spec text.\n\n"
            "### Part B — Device-level capability_keywords accuracy and coverage\n"
            "  1. From the hardware spec document, derive the complete expected set of hardware "
            "capability concepts the device implements.\n"
            "  2. Compare against the `capability_keywords` list in the storage JSON.\n"
            "  3. Report accuracy issues (wrong/spurious keywords not in the spec) and coverage "
            "gaps (capabilities described in the spec but absent from `capability_keywords`).  "
            "Use `register: \"_device_level\"` and `field: \"capability_keywords\"` for these.\n\n"
            "---\n\n"
            "## Output format\n"
            f"Write the complete evaluation to **{EVAL_FILE}** as a JSON array.  "
            "Each element must have exactly these fields:\n"
            "  - `register`   (string) — register name (e.g. \"WDOGLOAD\"), or "
            "\"_device_level\" for device-level issues\n"
            "  - `bank`       (string) — bank name, or \"\" for device-level issues\n"
            "  - `field`      (string) — aspect evaluated: "
            "\"write_effect\" | \"read_effect\" | \"keywords\" | \"capability_keywords\" | \"general\"\n"
            "  - `dimension`  (string) — \"accuracy\" | \"coverage\"\n"
            "  - `severity`   (string) — \"critical\" | \"major\" | \"minor\"\n"
            "  - `expected`   (string) — what the spec says should be described or listed\n"
            "  - `actual`     (string) — what the generated output currently says "
            "(quote the relevant fragment, or \"missing\" if absent)\n"
            "  - `issue`      (string) — one concise sentence describing the problem\n\n"
            "If there are **no issues at all**, write an empty JSON array `[]`.\n\n"
            "Rules:\n"
            "  - Every issue must be traceable to explicit spec text — do not invent issues.\n"
            "  - One JSON entry per distinct problem; do not merge unrelated issues.\n\n"
            "## Workflow\n\n"
            "**Step 1 — Per-register evaluation (print to console)**\n"
            "For each register, print a short evaluation block in this format:\n\n"
            "```\n"
            "### <REGISTER_NAME> (<bank_name>)\n"
            "- write_side_effect: <PASS | issues found>\n"
            "- read_side_effect:  <PASS | issues found>\n"
            "- keywords:          <PASS | issues found>\n"
            "```\n\n"
            "This lets you reason through every register before producing the final list.\n\n"
            "**Step 2 — Write issues to file**\n"
            f"After reviewing all registers, write the complete JSON array to `{EVAL_FILE}`.\n"
            "Include every issue identified across all registers and the device-level "
            "`capability_keywords` check.\n"
            "Do NOT omit issues to keep the list short."
        )
        print(f"  [S2] Sending prompt …")
        event = await session.send_and_wait(
            prompt,
            attachments=attachments_list or None,
            timeout=SESSION_TIMEOUT,
        )
        text = _event_text(event)
        # Dump full agent response for diagnosis
        print(f"  [S2] ── Full agent response ({'%d chars' % len(text)}) ──────────────")
        print(text if text else "(empty)")
        print(f"  [S2] ────────────────────────────────────────────────────────────────")

        # Read the evaluation file
        issues: list = []
        if EVAL_FILE.exists():
            mtime = EVAL_FILE.stat().st_mtime
            raw = EVAL_FILE.read_text(encoding="utf-8").strip()
            print(f"  [S2] {EVAL_FILE.name} exists (mtime={mtime:.0f}, {len(raw)} chars)")
            print(f"  [S2] ── Raw eval file content ────────────────────────────────────")
            print(raw[:2000] + (" …(truncated)" if len(raw) > 2000 else ""))
            print(f"  [S2] ──────────────────────────────────────────────────────────────")
            try:
                # strip markdown fences if the agent wrapped the JSON
                if raw.startswith("```"):
                    lines = raw.splitlines()
                    raw = "\n".join(
                        l for l in lines if not l.startswith("```")
                    )
                issues = json.loads(raw)
                if not isinstance(issues, list):
                    print(f"  [S2] WARNING: parsed JSON is not a list (type={type(issues).__name__}); value={str(issues)[:200]}")
                    issues = []
                print(f"  [S2] Issues found: {len(issues)}")
                for i, issue in enumerate(issues[:10]):   # show first 10 for diagnosis
                    print(f"  [S2]   [{i}] {json.dumps(issue, ensure_ascii=False)[:200]}")
                if len(issues) > 10:
                    print(f"  [S2]   … ({len(issues) - 10} more issues not shown)")
            except Exception as exc:
                print(f"  [S2] WARNING: could not parse {EVAL_FILE}: {exc}")
        else:
            print(f"  [S2] WARNING: {EVAL_FILE} was not written by the agent.")

        # --- Begin scoring rubric ---
        # Each register starts at 10 points. Deduct per issue:
        #   Critical: -4, Major: -2, Minor: -1. Min score: 0.
        # Registers with no issues score 10/10.
        # total_score = sum(all register scores) / (10 × number of registers).
        # Device-level issues (register == '_device_level') are not scored per register.
        _all_reg_names: list[str] = []
        try:
            _app_root = str(WORKSPACE_ROOT)
            if _app_root not in sys.path:
                sys.path.insert(0, _app_root)
            from app.modules.intelligence.tools.simics_device_tools.device_storage import (  # type: ignore
                get_device_storage as _get_storage,
            )
            _storage = _get_storage(project_id=project_id, device_name=device_name)
            _all_reg_names = [
                rec.get("reg_name") or nid
                for nid, rec in _storage.all_registers().items()
                if rec.get("status") == "done"
            ]
        except Exception as _e:
            print(f"  [S2] WARNING: could not load register list from storage: {_e}")
        reg_scores: dict[str, int] = {reg: 10 for reg in _all_reg_names}
        reg_issues: dict[str, list] = {reg: [] for reg in _all_reg_names}
        for issue in issues:
            reg = issue.get('register', '')
            if reg == '_device_level':
                continue
            if reg not in reg_scores:
                reg_scores[reg] = 10
                reg_issues[reg] = []
            sev = issue.get('severity', '').lower()
            if sev == 'critical':
                reg_scores[reg] -= 4
            elif sev == 'major':
                reg_scores[reg] -= 2
            elif sev == 'minor':
                reg_scores[reg] -= 1
            reg_issues[reg].append(issue)
        # Clamp scores to 0
        for reg in reg_scores:
            if reg_scores[reg] < 0:
                reg_scores[reg] = 0
        num_regs = len(reg_scores)
        total_score = sum(reg_scores.values()) / (10 * num_regs) if num_regs else 0.0
        print("\n[S2] Register Side-Effect Scoring Summary:")
        for reg, score in reg_scores.items():
            print(f"  - {reg}: {score}/10 ({len(reg_issues[reg])} issues)")
        print(f"[S2] Total Score: {total_score:.2%} ({sum(reg_scores.values())}/{10 * num_regs})\n")
        print("[S2] Scoring rubric: Start from 10, deduct Critical: -4, Major: -2, Minor: -1 per issue. Min 0.")
        print("      Registers with no issues score 10/10. total_score = sum / (10 × N registers).")
        return text, issues
    finally:
        await session.destroy()


# ---------------------------------------------------------------------------
# Session 3 — refine analyze_register_side_effect_tool.py generically
# ---------------------------------------------------------------------------
async def run_session_3(client: CopilotClient, iteration: int) -> str:
    """Read reg_evaluation.json and improve the tool prompts/logic generically."""
    print(f"  [S3] Creating session …")
    session = await client.create_session(
        on_permission_request=PermissionHandler.approve_all,
        working_directory=str(WORKSPACE_ROOT),
        model="claude-sonnet-4.6",
        system_message={
            "mode": "replace",
            "content": (
                "You are a code improvement agent specialising in LLM prompt "
                "engineering and Python.  You improve the quality of LLM-generated "
                "register side-effect descriptions by refining the prompts and "
                "analysis logic in the tool, without adding any device-specific code."
            ),
        },
    )
    try:
        prompt = (
            "## Context\n\n"
            f"The file `{EVAL_FILE}` contains a JSON array of quality issues "
            "found in the output of `analyze_register_side_effect_tool.py` when "
            "compared against a real hardware device specification and the IP-XACT register description. "
            "Each issue shows what the LLM generated vs. what the hardware spec says.\n\n"
            f"The tool implementation is at `{TOOL_FILE}`.\n\n"
            "## Your task\n\n"
            "**Step 1 — Read both files in full before doing anything else.**\n"
            f"  - Read `{EVAL_FILE}` to understand what issues exist.\n"
            f"  - Read `{TOOL_FILE}` completely so you understand the exact current "
            "source, including how prompt strings are constructed (they are assembled "
            "from concatenated Python string literals and f-strings, NOT simple "
            "single-line strings).\n\n"
            "**Step 2 — Identify root causes.**\n"
            "Find patterns in the issues that point to systematic gaps in the "
            "LLM prompt instructions or analysis logic.\n\n"
            "**Step 3 — Edit the tool file in place.**\n"
            "Use your file-editing tools to apply the minimum changes needed.\n"
            "Because the prompts are built from concatenated string literals you MUST:\n"
            "  a. Identify the exact variable, constant, or inline string expression "
            "     that contains the text you want to improve.\n"
            "  b. Use a replace-in-file edit that matches the surrounding code context "
            "     (at least 3 lines before and after the target), NOT a bare prompt-text "
            "     search.\n"
            "  c. Never attempt to match a prompt fragment that spans multiple "
            "     concatenated string literals as a single search string.\n\n"
            "Improvements may include:\n"
            "  - Clarifying or expanding the LLM prompt instructions so the model "
            "    generates more accurate and complete write_effect / read_effect descriptions.\n"
            "  - Adding or improving guidance about what level of detail is expected.\n"
            "  - Improving keyword extraction guidance.\n"
            "  - Fixing any logic issues in how context is assembled or chunks are merged.\n\n"
            "## Hard constraints\n\n"
            "- **Do NOT** add any device-specific logic, register-specific rules, "
            "or device-name-specific branches (e.g. nothing about 'wdt', 'watchdog', "
            "'WDOG*').  All changes must be generic improvements that benefit any DML device.\n"
            "- Do NOT change the public API (`arun`, `run` method signatures or return format).\n"
            "- Do NOT change any non-prompt Python logic unless there is a clear bug.\n"
            "- Keep all existing comments and docstrings; update them if the changes "
            "require it.\n"
            "- Make the minimum changes necessary to fix the identified root causes.\n"
            "- **Keep prompts concise and efficient**: remove redundant instructions, "
            "avoid over-specifying obvious steps, and prefer shorter directive sentences "
            "over verbose explanatory paragraphs.  Every word in the prompt should earn "
            "its place by measurably narrowing the output space or improving precision.\n\n"
            "## Documentation\n\n"
            f"After saving the tool file, **append** a Markdown section to `{REFINEMENT_LOG}` "
            f"(create the file if it does not exist).  The section must start with:\n\n"
            f"```\n## Iteration {iteration} — <one-line title>\n```\n\n"
            "and must contain:\n"
            "  - **Root causes identified** — bullet list of the systematic prompt/logic gaps found.\n"
            "  - **Changes made** — for each change: the function/constant edited, "
            "what was changed, and why it addresses the root cause.\n"
            "  - **Issues addressed** — list of `register / field / dimension` triples "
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

        # Dump a refinement report summarising what changed in this iteration.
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
            max_lines  = 80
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
    """Stage and commit any changes to the tool file."""
    tool_rel = str(TOOL_FILE.relative_to(WORKSPACE_ROOT))
    log_rel  = str(REFINEMENT_LOG.relative_to(WORKSPACE_ROOT))
    msg = f"refine: generic analyze_register_side_effect improvements (iteration {iteration})"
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
# Main loop
# ---------------------------------------------------------------------------
async def main(project_id: str, device_name: str) -> None:
    print("=" * 70)
    print("Register side-effect refinement loop")
    print(f"  project  : {project_id}")
    print(f"  device   : {device_name}")
    print(f"  max iters: {MAX_ITERATIONS}")
    print(f"  timeout  : {SESSION_TIMEOUT}s per session")
    print(f"  hw spec  : {HW_SPEC_MD}")
    print(f"  tool file: {TOOL_FILE}")
    print(f"  eval file: {EVAL_FILE}")
    print(f"  refine log: {REFINEMENT_LOG}")
    print("=" * 70)

    config = _make_config()
    client = CopilotClient(config)

    try:
        await client.start()
        print("Copilot CLI client started.\n")

        prev_total_score = None
        prev_issues = None
        prev_storage = None
        prev_eval = None
        reuse_prev = False
        for iteration in range(1, MAX_ITERATIONS + 1):
            print(f"\n{'=' * 60}")
            print(f"ITERATION {iteration}/{MAX_ITERATIONS}")
            print(f"{'=' * 60}")
            # --- Session 1: analyze registers ---
            print("\n[Session 1] Running register side-effect analysis …")
            run_session_1(iteration, project_id, device_name)

            # --- Session 2: evaluate results and score ---
            print("\n[Session 2] Evaluating results against spec …")
            _, issues = await run_session_2(client, iteration, project_id, device_name)

            # --- Extract total score from scoring printout ---
            def get_total_score():
                try:
                    if EVAL_FILE.exists():
                        raw = EVAL_FILE.read_text(encoding="utf-8").strip()
                        import json as _json
                        _issues = _json.loads(raw) if raw else []
                        # Populate all done registers at 10 (includes registers with no issues).
                        _all_regs: list[str] = []
                        try:
                            _app = str(WORKSPACE_ROOT)
                            if _app not in sys.path:
                                sys.path.insert(0, _app)
                            from app.modules.intelligence.tools.simics_device_tools.device_storage import (  # type: ignore
                                get_device_storage as _gs,
                            )
                            _st = _gs(project_id=project_id, device_name=device_name)
                            _all_regs = [
                                rec.get("reg_name") or nid
                                for nid, rec in _st.all_registers().items()
                                if rec.get("status") == "done"
                            ]
                        except Exception:
                            pass
                        _reg_scores: dict[str, int] = {reg: 10 for reg in _all_regs}
                        for issue in _issues:
                            reg = issue.get('register', '')
                            if reg == '_device_level':
                                continue
                            if reg not in _reg_scores:
                                _reg_scores[reg] = 10
                            sev = issue.get('severity', '').lower()
                            if sev == 'critical':
                                _reg_scores[reg] -= 4
                            elif sev == 'major':
                                _reg_scores[reg] -= 2
                            elif sev == 'minor':
                                _reg_scores[reg] -= 1
                        for reg in _reg_scores:
                            if _reg_scores[reg] < 0:
                                _reg_scores[reg] = 0
                        n = len(_reg_scores)
                        return sum(_reg_scores.values()) / (10 * n) if n else 0.0, n
                except Exception as e:
                    print(f"[Post-handle] Could not compute score: {e}")
                return None, None

            total_score, max_score = get_total_score()
            print(f"[Main] Total Score after evaluation: {total_score:.2%} (across {max_score} registers)")

            if not issues:
                print(
                    f"\n✓ No issues found in iteration {iteration}. "
                    "Stopping refinement loop."
                )
                break

            print(f"\n  Found {len(issues)} issue(s). Proceeding to refinement.")

            # --- Session 3: refine tool ---
            print("\n[Session 3] Refining analyze_register_side_effect_tool.py …")
            await run_session_3(client, iteration)

            # --- Re-run improved tool ---
            print("\n[Session 1b] Running improved register side-effect analysis …")
            run_session_1(iteration, project_id, device_name)

            # --- Re-evaluate and score ---
            print("\n[Session 2b] Evaluating improved results against spec …")
            _, issues_b = await run_session_2(client, iteration, project_id, device_name)
            total_score_b, max_score_b = get_total_score()
            print(f"[Main] Total Score after improvement: {total_score_b:.2%} (across {max_score_b} registers)")

            # --- Post-handle: revert if not improved ---
            if total_score_b is not None and total_score is not None and total_score_b <= total_score:
                print("[Post-handle] Score did not improve. Reverting tool file only.")
                # Revert only the tool file
                subprocess.run(["git", "-C", str(WORKSPACE_ROOT), "checkout", "HEAD", "--", str(TOOL_FILE)], check=False)
                print("[Post-handle] Reverted tool file to previous version.")
                # Optionally log the failed attempt
                with open(WORKSPACE_ROOT / "refinement_log.md", "a") as logf:
                    logf.write(f"\n### Iteration {iteration}: Tool file reverted due to no score improvement.\n")
                continue
            else:
                print("[Post-handle] Score improved or first run. Proceeding.")

            # --- Git commit ---
            print("\n[Git] Committing changes …")
            git_commit(iteration)

            # --- Clear eval file for next iteration ---
            if EVAL_FILE.exists():
                EVAL_FILE.unlink()
                print(f"\n[Cleanup] Removed {EVAL_FILE.name} for next iteration.")

        print(f"\nReached maximum iterations ({MAX_ITERATIONS}). Done.")

    finally:
        print("\nStopping Copilot CLI client …")
        await client.stop()
        print("Done.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Iterative register side-effect quality improvement loop."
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
        "--hw-spec-md",
        type=Path,
        default=None,
        help="Path to register-level hardware spec markdown (default: built-in HW_SPEC_MD)",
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
    if args.session_timeout is not None:
        SESSION_TIMEOUT = args.session_timeout
    if args.max_iterations is not None:
        MAX_ITERATIONS = args.max_iterations
    asyncio.run(main(project_id=args.project_id, device_name=args.device_name))
