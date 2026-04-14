"""Integration test: scip_dml.prepare_dls_tools runs real cargo for dml-language-server.

Skipped in default CI (`pytest unit-tests/ -m "not integration"`). Run locally with::

    uv run pytest unit-tests/test_scip_dml_prepare_dls.py -m integration

Requires a checked-out ``dml-language-server`` submodule and ``cargo`` on PATH.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "scip"))


def _submodule_tree_present(root: Path) -> bool:
    """Match prepare_dls_tools(): need .git or Cargo.toml under the DLS root."""
    return root.is_dir() and (
        (root / ".git").exists() or (root / "Cargo.toml").exists()
    )


@pytest.mark.integration
def test_prepare_dls_tools_builds_dfa_and_dls_with_real_cargo(monkeypatch, tmp_path):
    import scip_dml

    root = scip_dml._DLS_ROOT
    if not _submodule_tree_present(root):
        pytest.skip(
            "dml-language-server missing; run: git submodule update --init dml-language-server"
        )
    if shutil.which("cargo") is None:
        pytest.skip("cargo not on PATH")

    monkeypatch.delenv("DLS_ROOT", raising=False)

    release = root / "target" / "release"
    release.mkdir(parents=True, exist_ok=True)

    stashed: list[tuple[Path, Path]] = []

    def stash(name: str) -> None:
        bin_path = release / name
        if not bin_path.is_file():
            return
        backup = tmp_path / f"{name}.bak"
        shutil.copy2(bin_path, backup)
        bin_path.unlink()
        stashed.append((bin_path, backup))

    stash("dfa")
    stash("dls")

    try:
        result_root = scip_dml.prepare_dls_tools()

        assert result_root.resolve() == root.resolve()
        dfa = release / "dfa"
        dls = release / "dls"
        assert dfa.is_file(), f"expected cargo to produce {dfa}"
        assert dls.is_file(), f"expected cargo to produce {dls}"
        assert os.access(dfa, os.X_OK), f"{dfa} is not executable"
        assert os.access(dls, os.X_OK), f"{dls} is not executable"
        assert os.environ.get("DLS_ROOT") == str(root)
    except Exception:
        for bin_path, backup in stashed:
            if backup.exists() and not bin_path.is_file():
                shutil.copy2(backup, bin_path)
        raise
    finally:
        for _, backup in stashed:
            if backup.exists():
                backup.unlink()
