#!/bin/sh
# Mac and Linux: double-click, or run ./start.command
cd "$(dirname "$0")" || exit 1
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "This needs Python 3.10 or newer. Get it from https://www.python.org/downloads/ and try again."
  exit 1
fi
[ -x .venv/bin/python ] || python3 -m venv .venv || exit 1
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt || exit 1
exec .venv/bin/python app.py "$@"
