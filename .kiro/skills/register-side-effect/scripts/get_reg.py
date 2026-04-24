"""get_reg.py — Lightweight register item lookup (no external dependencies).

Reads a previously extracted JSON file produced by extract_registers.py and
prints the full data for a single (bank, register) pair to stdout as JSON.

Uses only Python stdlib — safe to run in parallel without uv lock contention.

Usage:
    python3 .kiro/skills/register-side-effect/scripts/get_reg.py \
        --file <device-name>-extract.json \
        --bank <bank_name> \
        --register <register_name>

If bank_name is not found, retries with '<device_name>.<bank_name>' automatically.
"""

import argparse
import json
import sys
from pathlib import Path


def get_register_items(json_file: str, bank_name: str, register_name: str) -> dict:
    """Return the full data dict for one (bank, register) pair.

    Falls back to '<device_name>.<bank_name>' if bank_name is not found directly.
    Returns {"error": "..."} if the bank or register is not found.
    """
    data = json.loads(Path(json_file).read_text())
    banks = data.get("banks", [])

    def _find_bank(name: str):
        for b in banks:
            if b["bank_name"] == name:
                return b
        return None

    bank = _find_bank(bank_name)
    if bank is None:
        device_name = data.get("device", "")
        qualified = f"{device_name}.{bank_name}" if device_name else None
        if qualified:
            bank = _find_bank(qualified)
        if bank is None:
            tried = f"'{bank_name}'" + (f" and '{qualified}'" if qualified else "")
            return {"error": f"Bank {tried} not found in '{json_file}'"}

    for reg in bank.get("registers", []):
        if reg["reg_name"] == register_name:
            return reg
    return {"error": f"Register '{register_name}' not found in bank '{bank['bank_name']}'"}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Look up one register from an extracted JSON file (no uv/deps needed)."
    )
    parser.add_argument("--file",     required=True, help="Path to <device>-extract.json")
    parser.add_argument("--bank",     required=True, help="Bank name")
    parser.add_argument("--register", required=True, help="Register name")
    args = parser.parse_args()

    result = get_register_items(args.file, args.bank, args.register)
    print(json.dumps(result, indent=2))
    if "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    main()
