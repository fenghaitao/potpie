#!/usr/bin/env python3
"""
Clean up old CI logfire session backup directories.

Backup directories are created by the CI workflow with the naming convention:
    <workflow>_<run_id>_<sha8>_<YYYYMMDD>_<HHMMSS>/

This script deletes directories older than --keep-latest-days days for the
specified --target-workflow.

Usage:
    python scripts/clean_ci_logs.py
    python scripts/clean_ci_logs.py --keep-latest-days 14
    python scripts/clean_ci_logs.py --target-workflow daily-ci-tests
    python scripts/clean_ci_logs.py --backup-dir /some/other/path --keep-latest-days 3 --dry-run
"""

import argparse
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Mapping from the user-facing workflow name (--target-workflow) to the prefix
# produced by the CI backup step:
#   WORKFLOW_SAFE=$(echo "${GITHUB_WORKFLOW}" | tr ' /' '-' | tr -cd '[:alnum:]_-')
# "Unit Tests"      → "Unit-Tests"
# "Daily CI Tests"  → "Daily-CI-Tests"
_WORKFLOW_PREFIX_MAP: dict[str, str] = {
    "unit-tests": "Unit-Tests",
    "daily-ci-tests": "Daily-CI-Tests",
}

# Matches the trailing timestamp appended by the CI backup step:
#   <workflow>_<run_id>_<sha8>_YYYYMMDD_HHMMSS
_TIMESTAMP_RE = re.compile(r"_(\d{8})_(\d{6})$")


def _parse_timestamp(name: str) -> datetime | None:
    """Extract the YYYYMMDD_HHMMSS timestamp from a backup directory name."""
    m = _TIMESTAMP_RE.search(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def clean_logs(
    backup_dir: Path,
    keep_latest_days: int,
    workflow_prefix: str,
    dry_run: bool,
) -> None:
    if not backup_dir.exists():
        print(f"Backup directory does not exist: {backup_dir}", file=sys.stderr)
        sys.exit(1)

    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=keep_latest_days)
    print(
        f"Scanning: {backup_dir}\n"
        f"Workflow prefix: {workflow_prefix!r}\n"
        f"Cutoff: {cutoff.strftime('%Y-%m-%d %H:%M:%S UTC')} "
        f"(keep last {keep_latest_days} day(s))\n"
        f"Dry run: {dry_run}\n"
    )

    candidates = sorted(
        (d for d in backup_dir.iterdir() if d.is_dir() and d.name.startswith(workflow_prefix)),
        key=lambda d: d.name,
    )

    if not candidates:
        print(f"No directories found matching prefix {workflow_prefix!r}.")
        return

    deleted = 0
    kept = 0
    skipped = 0

    for d in candidates:
        ts = _parse_timestamp(d.name)
        if ts is None:
            # Fall back to directory mtime if name doesn't have a timestamp
            ts = datetime.fromtimestamp(d.stat().st_mtime, tz=timezone.utc)
            print(f"  [no timestamp in name, using mtime] {d.name}  →  {ts.strftime('%Y-%m-%d %H:%M:%S UTC')}")

        if ts < cutoff:
            age_days = (datetime.now(tz=timezone.utc) - ts).days
            if dry_run:
                print(f"  [dry-run] would delete ({age_days}d old): {d.name}")
            else:
                shutil.rmtree(d)
                print(f"  deleted ({age_days}d old): {d.name}")
            deleted += 1
        else:
            age_days = (datetime.now(tz=timezone.utc) - ts).days
            print(f"  kept    ({age_days}d old): {d.name}")
            kept += 1

    print(
        f"\nSummary: {deleted} deleted, {kept} kept"
        + (" (dry-run — nothing actually removed)" if dry_run else "")
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Clean old CI logfire session backup directories.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--backup-dir",
        default="/nfs/site/disks/ssm_jinlongj_001/potpie-ci-logs",
        help="Root directory containing CI backup subdirectories.",
    )
    parser.add_argument(
        "--keep-latest-days",
        type=int,
        default=7,
        help="Number of days to keep. Directories older than this are deleted.",
    )
    parser.add_argument(
        "--target-workflow",
        default="unit-tests",
        choices=list(_WORKFLOW_PREFIX_MAP.keys()),
        help="Which workflow's backups to clean.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be deleted without actually deleting anything.",
    )
    args = parser.parse_args()

    if args.keep_latest_days < 0:
        parser.error("--keep-latest-days must be a non-negative integer.")

    workflow_prefix = _WORKFLOW_PREFIX_MAP[args.target_workflow]
    clean_logs(
        backup_dir=Path(args.backup_dir),
        keep_latest_days=args.keep_latest_days,
        workflow_prefix=workflow_prefix,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
