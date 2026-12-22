#!/usr/bin/env bash
set -euo pipefail

# MetaBot Search Kit — macOS one-step installer
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN=""

for candidate in python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v "$candidate")"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "Error: python3 (3.10+) not found. Install via: brew install python@3.12" >&2
  exit 1
fi

echo "==> Using Python: $PYTHON_BIN ($("$PYTHON_BIN" --version))"

if [[ ! -d "$REPO_DIR/.venv" ]]; then
  echo "==> Creating virtual environment at $REPO_DIR/.venv"
  "$PYTHON_BIN" -m venv "$REPO_DIR/.venv"
fi

echo "==> Installing dependencies from requirements.txt"
"$REPO_DIR/.venv/bin/python" -m pip install --upgrade pip >/dev/null
"$REPO_DIR/.venv/bin/python" -m pip install -r "$REPO_DIR/requirements.txt"

if [[ ! -f "$REPO_DIR/.env" && -f "$REPO_DIR/.env.example" ]]; then
  cp "$REPO_DIR/.env.example" "$REPO_DIR/.env"
  chmod 600 "$REPO_DIR/.env"
  echo "==> Created .env from .env.example (fill in your API keys as needed)"
fi

chmod +x "$REPO_DIR/bin/sqsearch"

echo "==> Running offline health check (doctor)"
"$REPO_DIR/bin/sqsearch" doctor || true

cat <<EOF

Install complete. Add to your shell profile (~/.zshrc):
  export PATH="$REPO_DIR/bin:\$PATH"

Or invoke directly:
  $REPO_DIR/bin/sqsearch web "OpenAI latest model" -n 8
EOF
