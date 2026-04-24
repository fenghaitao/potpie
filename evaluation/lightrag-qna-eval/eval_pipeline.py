#!/usr/bin/env python3
"""
eval_pipeline.py – unified end-to-end LightRAG QnA evaluation pipeline.

Steps performed:
  1. (Optional) Parse the LightRAG repo into Potpie's Neo4j graph database.
       Skipped if --skip-parse is set or if the project is already parsed.
  2. Run ``potpie-cli lightrag ingest`` (Neo4j → LightRAG on-disk stores).
       Skipped with --skip-ingest.
  3. Query LightRAG for every question in the dataset and build an
       evaluation dataset JSON (question / answer / ground_truth / contexts).
  4. Run RAGAS evaluation on that dataset and write results to the
       ``results/`` directory.

Usage (typical first run):
    source .env
    .venv/bin/python evaluation/lightrag-qna-eval/eval_pipeline.py \\
        --repo-path link-to-lightrag-repo \\
        --user-id   defaultuser \\
        --dataset   evaluation/lightrag-qna-eval/sample_dataset.json

Usage (re-evaluate after ingest already done):
    .venv/bin/python evaluation/lightrag-qna-eval/eval_pipeline.py \\
        --project-id <id> \\
        --skip-parse --skip-ingest

Full option list:
    --repo-path     PATH   Path to the LightRAG repo to parse (default: link-to-lightrag-repo)
    --branch        BRANCH Git branch to parse (default: current branch)
    --project-id    ID     Potpie project ID; if omitted, resolved automatically after parse
    --user-id       USER   User ID for LightRAG workspace (default: defaultuser)
    --dataset       FILE   Dataset JSON path (default: sample_dataset.json next to this script)
    --output-dir    DIR    Directory for results (default: results/)
    --mode          MODE   LightRAG query mode: local|global|hybrid|mix|naive (default: hybrid)
    --skip-parse           Skip parsing step (project must already exist in Postgres + Neo4j)
    --skip-ingest          Skip LightRAG ingest step (workspace must already be built)
    --skip-query           Skip query step (reuse existing eval_dataset.json for evaluation only)
    --force-parse          Pass --force to the parser (re-parse even if commit unchanged)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

# ── path setup ────────────────────────────────────────────────────────────────
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_EVAL_DIR = Path(__file__).resolve().parent
_RESULTS_DIR = _EVAL_DIR / "results"

if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_ENV_FILE = _REPO_ROOT / ".env"
if _ENV_FILE.exists():
    try:
        from dotenv import load_dotenv
        load_dotenv(_ENV_FILE, override=False)
    except ImportError:
        pass


# ── helpers ───────────────────────────────────────────────────────────────────

def _sep(title: str = "") -> None:
    line = "=" * 70
    if title:
        print(f"\n{line}", flush=True)
        print(f"  {title}", flush=True)
        print(line, flush=True)
    else:
        print(line, flush=True)


def _run_cli(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run a potpie-cli sub-command via subprocess (preserves rich output)."""
    python = str(_REPO_ROOT / ".venv" / "bin" / "python")
    cli = str(_REPO_ROOT / "potpie_cli.py")
    cmd = [python, cli] + list(args)
    print(f"\n  $ {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd, cwd=str(_REPO_ROOT), check=check)


def _resolve_project_id_after_parse(user_id: str, repo_path: str, branch: str) -> str | None:
    """Look up the project ID from the database for the given repo + branch.

    Match order:
      1. repo_name + branch exact match
      2. repo_name substring match (any branch)
      3. If repo_path is the default placeholder (link-to-lightrag-repo) or the
         directory does not exist, also try matching any project whose repo_name
         contains "lightrag" — so ``--skip-parse`` finds the right project even
         when no symlink is set up.
    """
    try:
        import app.core.models  # noqa: F401 – register ORM mappers
        from app.core.database import SessionLocal
        from app.modules.projects.projects_service import ProjectService

        db = SessionLocal()
        try:
            svc = ProjectService(db)
            loop = asyncio.new_event_loop()
            try:
                projects = loop.run_until_complete(svc.list_projects(user_id))
            finally:
                loop.close()

            repo_name = Path(repo_path).resolve().name
            for p in projects:
                p_repo = (p.get("repo_name") if isinstance(p, dict) else getattr(p, "repo_name", None)) or ""
                p_branch = (p.get("branch_name") if isinstance(p, dict) else getattr(p, "branch_name", None)) or ""
                p_id = (p.get("id") if isinstance(p, dict) else getattr(p, "id", None))
                if repo_name.lower() in p_repo.lower() and branch == p_branch:
                    return str(p_id)
            # Fallback: match repo name only (both directions: repo_name
            # substring of p_repo, or p_repo substring of repo_name, so
            # e.g. "LightRAG" matches "lightrag-dev" and vice-versa)
            for p in projects:
                p_repo = (p.get("repo_name") if isinstance(p, dict) else getattr(p, "repo_name", None)) or ""
                p_id = (p.get("id") if isinstance(p, dict) else getattr(p, "id", None))
                if (repo_name.lower() in p_repo.lower()
                        or p_repo.lower() in repo_name.lower()):
                    return str(p_id)
            # Last-resort: if the repo path does not exist on disk (e.g. the
            # default symlink was never created), search for any project whose
            # repo_name contains "lightrag".  Avoids picking whatever happens
            # to be the last-used project in ~/.potpie/config.yaml.
            if not Path(repo_path).resolve().exists():
                for p in projects:
                    p_repo = (p.get("repo_name") if isinstance(p, dict) else getattr(p, "repo_name", None)) or ""
                    p_id = (p.get("id") if isinstance(p, dict) else getattr(p, "id", None))
                    if "lightrag" in p_repo.lower():
                        return str(p_id)
        finally:
            db.close()
    except Exception as e:
        print(f"  [WARN] Could not resolve project ID automatically: {e}", flush=True)
    return None


def _get_last_project_from_config() -> str | None:
    """Read last parsed project ID from ~/.potpie/config.yaml."""
    try:
        import yaml
        config_path = Path.home() / ".potpie" / "config.yaml"
        if config_path.exists():
            with open(config_path) as f:
                cfg = yaml.safe_load(f) or {}
            pid = cfg.get("last_project", {}).get("id")
            if pid:
                return str(pid)
    except Exception:
        pass
    return None


# ── pipeline steps ────────────────────────────────────────────────────────────

def step_parse(repo_path: str, branch: str, user_id: str, force: bool) -> None:
    _sep("STEP 1 – Parsing repo into Neo4j")
    extra = ["--force"] if force else []
    _run_cli(
        "parse", "repo", repo_path,
        "--branch", branch,
        "--user-id", user_id,
        "--no-lightrag",          # We run ingest explicitly in step 2
        *extra,
    )
    print("  ✅ Parsing complete.", flush=True)


def step_ingest(project_id: str, user_id: str) -> None:
    _sep("STEP 2 – LightRAG ingest (Neo4j → on-disk stores)")
    _run_cli("lightrag", "ingest", "--project", project_id, "--user-id", user_id)
    print("  ✅ Ingest complete.", flush=True)


async def step_query(
    project_id: str,
    user_id: str,
    dataset_path: Path,
    output_path: Path,
    mode: str,
) -> None:
    """Async wrapper that delegates to the subprocess-based query step.

    This avoids importing a non-existent package and reuses the
    implementation in step_query_subprocess.
    """
    step_query_subprocess(
        project_id=project_id,
        user_id=user_id,
        dataset_path=dataset_path,
        output_path=output_path,
        mode=mode,
    )


def step_query_subprocess(
    project_id: str,
    user_id: str,
    dataset_path: Path,
    output_path: Path,
    mode: str,
    enable_logfire: bool = False,
) -> None:
    """Run query_and_build_dataset.py as a subprocess (avoids import cycle)."""
    _sep("STEP 3 – Querying LightRAG for each question")
    python = str(_REPO_ROOT / ".venv" / "bin" / "python")
    script = str(_EVAL_DIR / "query_and_build_dataset.py")
    cmd = [
        python, script,
        "--project-id", project_id,
        "--user-id", user_id,
        "--dataset", str(dataset_path),
        "--output", str(output_path),
        "--mode", mode,
    ]
    if enable_logfire:
        cmd.append("--logfire")
    print(f"  $ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, cwd=str(_REPO_ROOT), check=False)
    if result.returncode != 0:
        print("[ERROR] query_and_build_dataset.py failed.", file=sys.stderr)
        sys.exit(result.returncode)
    print("  ✅ Dataset built.", flush=True)


def step_evaluate_subprocess(
    dataset_path: Path,
    output_dir: Path,
    traces_dir: Path | None = None,
) -> None:
    """Run evaluate_with_ragas.py as a subprocess."""
    _sep("STEP 4 – RAGAS evaluation")
    python = str(_REPO_ROOT / ".venv" / "bin" / "python")
    script = str(_EVAL_DIR / "evaluate_with_ragas.py")
    cmd = [
        python, script,
        "--dataset", str(dataset_path),
        "--output", str(output_dir),
    ]
    if traces_dir is not None:
        cmd += ["--traces-dir", str(traces_dir)]
    print(f"  $ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, cwd=str(_REPO_ROOT), check=False)
    if result.returncode != 0:
        print("[ERROR] evaluate_with_ragas.py failed.", file=sys.stderr)
        sys.exit(result.returncode)
    print("  ✅ Evaluation complete.", flush=True)


# ── main ──────────────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="End-to-end LightRAG QnA evaluation pipeline.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--repo-path", default=str(_REPO_ROOT / "link-to-lightrag-repo"),
                   help="Path to repo to parse (default: link-to-lightrag-repo)")
    p.add_argument("--branch", default=None,
                   help="Git branch (default: auto-detected)")
    p.add_argument("--project-id", "-p", default=None,
                   help="Potpie project ID; auto-resolved after parsing if omitted")
    p.add_argument("--user-id", "-u", default="defaultuser",
                   help="User ID for workspace (default: defaultuser)")
    p.add_argument("--dataset", "-d", default=None,
                   help="Dataset JSON (default: sample_dataset.json next to this script)")
    p.add_argument("--output-dir", "-o", default=str(_RESULTS_DIR),
                   help="Output directory for all results (default: results/)")
    p.add_argument("--mode", "-m", default="hybrid",
                   choices=["local", "global", "hybrid", "mix", "naive"],
                   help="LightRAG retrieval mode (default: hybrid)")
    p.add_argument("--skip-parse", action="store_true",
                   help="Skip parsing step")
    p.add_argument("--skip-ingest", action="store_true",
                   help="Skip LightRAG ingest step")
    p.add_argument("--skip-query", action="store_true",
                   help="Skip query step (use existing eval_dataset.json from a previous run)")
    p.add_argument("--skip-eval", action="store_true",
                   help="Skip RAGAS evaluation step (Steps 1-3 only)")
    p.add_argument("--force-parse", action="store_true",
                   help="Pass --force to the parser")
    p.add_argument(
        "--traces-dir",
        default=None,
        metavar="DIR",
        help=(
            "Directory containing logfire JSONL trace files written by the "
            "ConversationFileExporter (logfire.patch). "
            "Enables AgentBehaviorCompliance scoring in RAGAS evaluation. "
            "Example: --traces-dir .traces"
        ),
    )
    p.add_argument(
        "--logfire",
        action="store_true",
        default=False,
        help=(
            "Enable OTEL/logfire tracing during Step 3 (query). "
            "Unsets LOGFIRE_TOKEN so spans are written to disk instead of the cloud, "
            "creates the traces directory, and auto-populates --traces-dir for Step 4. "
            "Requires LOGFIRE_TOKEN to be unset (or will be unset automatically)."
        ),
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    start_pipeline = time.time()

    dataset_path = Path(args.dataset) if args.dataset else (_EVAL_DIR / "sample_dataset.json")
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    eval_dataset_path = output_dir / "eval_dataset.json"

    repo_path = str(Path(args.repo_path).resolve())

    # ── auto-detect branch ────────────────────────────────────────────────
    branch = args.branch
    if branch is None:
        try:
            from git import Repo as GitRepo
            branch = GitRepo(repo_path).active_branch.name
        except Exception:
            branch = "main"

    _sep("LightRAG QnA Evaluation Pipeline")
    print(f"  Repo path  : {repo_path}", flush=True)
    print(f"  Branch     : {branch}", flush=True)
    print(f"  User ID    : {args.user_id}", flush=True)
    print(f"  Dataset    : {dataset_path}", flush=True)
    print(f"  Output dir : {output_dir}", flush=True)
    print(f"  Mode       : {args.mode}", flush=True)
    print(f"  skip-parse : {args.skip_parse}", flush=True)
    print(f"  skip-ingest: {args.skip_ingest}", flush=True)
    print(f"  skip-query : {args.skip_query}", flush=True)
    print(f"  skip-eval  : {args.skip_eval}", flush=True)
    traces_dir = Path(args.traces_dir) if args.traces_dir else None
    # --logfire: force file-exporter mode and auto-populate traces_dir
    if args.logfire:
        os.environ.pop("LOGFIRE_TOKEN", None)
        default_traces = _REPO_ROOT / ".traces"
        default_traces.mkdir(parents=True, exist_ok=True)
        if traces_dir is None:
            traces_dir = default_traces
    print(f"  logfire    : {args.logfire}", flush=True)
    print(f"  traces-dir : {traces_dir or '(disabled — pass --traces-dir or --logfire to enable AgentBehaviorCompliance)'}", flush=True)
    _sep()

    project_id = args.project_id or os.getenv("LIGHTRAG_PROJECT_ID", "").strip() or None

    # Project ID is only needed for steps 1-3 (parse/ingest/query).
    _needs_project_id = not (args.skip_parse and args.skip_ingest and args.skip_query)

    # ── STEP 1: Parse ─────────────────────────────────────────────────────
    if not args.skip_parse:
        step_parse(repo_path, branch, args.user_id, args.force_parse)
        # After parsing, resolve project ID if not given
        if not project_id:
            project_id = _resolve_project_id_after_parse(args.user_id, repo_path, branch)
            if project_id:
                print(f"  Resolved project ID: {project_id}", flush=True)

    # Fallback resolution strategies
    if not project_id and _needs_project_id:
        # Try DB lookup by repo name even when --skip-parse is passed.
        # This ensures the correct project is selected when multiple projects
        # exist (e.g. avoid picking the "last used" project from config which
        # may be a completely different repo than the one we're evaluating).
        project_id = _resolve_project_id_after_parse(args.user_id, repo_path, branch)
        if project_id:
            print(f"  Resolved project ID from DB: {project_id}", flush=True)

    if not project_id and _needs_project_id:
        project_id = _get_last_project_from_config()
        if project_id:
            print(f"  Using last project from config: {project_id}", flush=True)

    if not project_id and _needs_project_id:
        print(
            "\n[ERROR] Cannot determine project ID.\n"
            "  Options:\n"
            "    1. Pass --project-id <id>\n"
            "    2. Set LIGHTRAG_PROJECT_ID in .env\n"
            "    3. Run without --skip-parse so it gets resolved automatically\n"
            "    4. Run: .venv/bin/python potpie_cli.py projects list",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── STEP 2: Ingest ────────────────────────────────────────────────────
    if not args.skip_ingest:
        step_ingest(project_id, args.user_id)

    # ── STEP 3: Query ─────────────────────────────────────────────────────
    if not args.skip_query:
        step_query_subprocess(
            project_id=project_id,
            user_id=args.user_id,
            dataset_path=dataset_path,
            output_path=eval_dataset_path,
            mode=args.mode,
            enable_logfire=args.logfire,
        )
    else:
        if not eval_dataset_path.exists():
            print(
                f"\n[ERROR] --skip-query was set but no eval dataset found at:\n"
                f"  {eval_dataset_path}\n"
                f"  Run without --skip-query first to generate it.",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"  Skipping query step; using existing {eval_dataset_path}", flush=True)

    # ── STEP 4: Evaluate ──────────────────────────────────────────────────
    if args.skip_eval:
        _sep("STEP 4 – RAGAS evaluation (skipped)")
        print("  Skipping evaluation step (--skip-eval set).", flush=True)
    else:
        step_evaluate_subprocess(eval_dataset_path, output_dir, traces_dir=traces_dir)

    total = time.time() - start_pipeline
    _sep()
    print(f"  🏁 Pipeline complete in {total:.1f}s", flush=True)
    print(f"  📁 All results in: {output_dir.resolve()}", flush=True)
    _sep()


if __name__ == "__main__":
    main()
