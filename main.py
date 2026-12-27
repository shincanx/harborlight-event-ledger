"""Harborlight Event Ledger sandbox entrypoint (predicted-predictions-week-01).

The make.fun sandbox is network-isolated and carries no secrets, so this
program does exactly one deterministic thing: it copies the bind-by-receipt
file PREDICTED.json that sits beside it in the repository to the output
directory the grader reads. The live trading strategy lives in bot.py and
runs on the entrant's own machine against predicted.gg; nothing here trades,
reads credentials, or touches the network.

Paths follow the competition kit: the repository is mounted at /bot (or
$MAKEFUN_BOT_DIR) and results are written to /output (or
$MAKEFUN_OUTPUT_DIR). When run from a plain checkout, __file__ locates the
repository root so a local smoke test behaves the same way. The copy is
byte-for-byte, which is what the twice-run identical-output check wants.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def repo_root() -> Path:
    """Where PREDICTED.json lives: the sandbox mount, else this file's folder."""
    mounted = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    if mounted:
        return Path(mounted)
    if Path("/bot/PREDICTED.json").is_file():
        return Path("/bot")
    return Path(__file__).resolve().parent


def output_dir() -> Path:
    """Where the grader looks: $MAKEFUN_OUTPUT_DIR, else /output."""
    configured = os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
    return Path(configured) if configured else Path("/output")


def main() -> int:
    source = repo_root() / "PREDICTED.json"
    target_dir = output_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(source, target_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"could not copy {source}: {exc}", file=sys.stderr)
        return 1
    # A plain entry.txt marker beside the bind file makes local grader-style
    # smoke tests easy to eyeball; the sealed scorer reads PREDICTED.json.
    (target_dir / "entry.txt").write_text(
        "Harborlight Event Ledger: PREDICTED.json copied for "
        "predicted-predictions-week-01.\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
