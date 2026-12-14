#!/usr/bin/env bash
set -euo pipefail

# Local cross-repository test runner against an editable ../py-herohealth checkout.
# Leaves pyproject.toml, manifest.json, and uv.lock untouched.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SDK_PATH="${HEROHEALTH_LOCAL_PATH:-$(cd "$REPO_ROOT/../py-herohealth" && pwd)}"
VENV_DIR="$REPO_ROOT/.venv-local-sdk"

if [[ ! -f "$SDK_PATH/pyproject.toml" ]]; then
    echo "Error: local py-herohealth checkout not found at $SDK_PATH" >&2
    exit 1
fi

cd "$REPO_ROOT"
echo "==> Testing ha-herohealth against local SDK at $SDK_PATH"
uv venv --clear --python 3.14 "$VENV_DIR"
uv pip install --python "$VENV_DIR/bin/python" \
    "pytest-homeassistant-custom-component==0.13.357" \
    "pytest==9.0.3" "pytest-asyncio==1.4.0" "pytest-cov==7.1.0" \
    "pytest-socket==0.8.0" "ruff==0.17.6"
uv pip install --python "$VENV_DIR/bin/python" --no-deps -e "$SDK_PATH"
uv pip install --python "$VENV_DIR/bin/python" \
    "python-dotenv>=1.2.4,<2" "websockets>=17.4,<18" "filelock>=4.3.1,<5"

"$VENV_DIR/bin/python" scripts/check_sdk_pin.py --skip-lock-check
"$VENV_DIR/bin/ruff" check .
"$VENV_DIR/bin/ruff" format --check .
"$VENV_DIR/bin/pytest" --disable-socket --allow-unix-socket
echo "==> Local cross-repository validation passed!"
