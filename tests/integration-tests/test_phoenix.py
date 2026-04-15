"""
Integration test: verify that `pydantic-deep --phoenix run "Hello"` completes
without errors against the Phoenix tracing server started by start.sh.

PHOENIX_PORT is written to .env by start.sh (via the Discovery Server session),
so load_dotenv() in the CLI picks it up automatically.

Usage (from repo root):
    .venv/bin/pytest tests/integration-tests/test_phoenix.py -v -s
"""
from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PYDANTIC_DEEP = _ROOT / ".venv" / "bin" / "pydantic-deep"


def _ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def test_pydantic_deep_run_with_phoenix():
    """pydantic-deep --phoenix run 'Hello' should exit 0 with Phoenix running."""
    timeout_seconds = 120
    cmd = [str(_PYDANTIC_DEEP), "--phoenix", "run", "Hello"]
    print(f"[{_ts()}] Running: {' '.join(cmd)}")

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(_ROOT),
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(
            f"pydantic-deep timed out after {timeout_seconds}s.\n"
            f"  partial stdout: {exc.stdout!r}\n"
            f"  partial stderr: {exc.stderr!r}"
        ) from exc

    print(f"[{_ts()}] exit code: {result.returncode}")
    if result.stdout:
        print(f"[{_ts()}] stdout:\n{result.stdout}")
    if result.stderr:
        print(f"[{_ts()}] stderr:\n{result.stderr}")

    assert result.returncode == 0, (
        f"pydantic-deep --phoenix run 'Hello' failed (exit {result.returncode}):\n"
        f"stdout:\n{result.stdout}\n\nstderr:\n{result.stderr}"
    )
