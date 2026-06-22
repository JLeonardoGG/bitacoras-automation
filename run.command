#!/bin/zsh
cd "$(dirname "$0")"

CODEX_PYTHON="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3"

if [[ -x "$CODEX_PYTHON" ]]; then
  PYTHON="$CODEX_PYTHON"
else
  PYTHON="$(command -v python3)"
fi

if [[ -z "$PYTHON" ]]; then
  echo "No se encontró Python 3."
  read -r "?Presiona Enter para cerrar."
  exit 1
fi

"$PYTHON" - <<'PY'
try:
    import openpyxl
except Exception:
    raise SystemExit("Falta openpyxl. Abre esta app desde Codex o instala openpyxl en Python 3.")
PY

if [[ $? -ne 0 ]]; then
  read -r "?Presiona Enter para cerrar."
  exit 1
fi

"$PYTHON" server.py --port 18765 --open
