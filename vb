#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# VestraBSD front-door wrapper (`./vb`).
# Works identically on Fedora Linux and macOS with zero third-party dependencies.
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

mkdir -p build/tools build/tmp build/logs
TMPDIR="${VB_TMPDIR:-$SCRIPT_DIR/build/tmp}"
export TMPDIR
PYTHONDONTWRITEBYTECODE=1
export PYTHONDONTWRITEBYTECODE

if [ -n "${VB_PYTHON:-}" ] && [ -x "$VB_PYTHON" ]; then
    PYTHON="$VB_PYTHON"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON="$(command -v python3)"
elif [ -x /usr/bin/python3 ]; then
    PYTHON="/usr/bin/python3"
elif [ -x /opt/homebrew/bin/python3 ]; then
    PYTHON="/opt/homebrew/bin/python3"
else
    echo "error: python3 is required to run ./vb (install python3 via dnf or brew/Xcode CLT)" >&2
    exit 1
fi

exec "$PYTHON" "$SCRIPT_DIR/tools/vb/main.py" "$@"
