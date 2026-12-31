#!/usr/bin/env bash
set -e
cd -- "$(dirname -- "$0")"
if [[ "${CONSOLE_UI_SOURCE:-0}" != "1" && -x ./dist/linux/ConsoleUI ]]; then
    exec ./dist/linux/ConsoleUI "$@"
fi
if [[ "${CONSOLE_UI_SOURCE:-0}" != "1" && -x ./dist/linux/ps5 ]]; then
    exec ./dist/linux/ps5 "$@"
fi
exec python3 main.py "$@"
