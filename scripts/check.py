#!/usr/bin/env python3
"""Cross-platform verification gate: ruff, mypy, pytest, and isolated offscreen smoke check."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(step: str, cmd: list[str], env: dict[str, str] | None = None) -> None:
    print(f"{step} Running: {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, cwd=ROOT, env=env)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def main() -> int:
    headless_env = os.environ | {"QT_QPA_PLATFORM": "offscreen"}
    _run("[1/4]", [sys.executable, "-m", "ruff", "check", "."])
    _run("[2/4]", [sys.executable, "-m", "mypy"])
    _run("[3/4]", [sys.executable, "-m", "pytest", "-q"], env=headless_env)
    _run("[4/4]", [sys.executable, "-m", "commander", "--smoke-check"], env=headless_env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
