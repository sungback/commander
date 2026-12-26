#!/bin/sh
# 커밋 및 완료 선언 전 필수 검증 하네스 (ruff + mypy + pytest + 격리 오프스크린 스모크)
set -e
cd "$(dirname "$0")/.."

if [ -x ".venv/bin/python" ]; then
    PYTHON=".venv/bin/python"
else
    PYTHON="python3"
fi

exec "$PYTHON" scripts/check.py "$@"
