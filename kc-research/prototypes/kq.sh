#!/bin/sh
# Wrapper: run the kq prototype from the repository root.
exec python3 "$(dirname "$0")/kq/cli.py" "$@"
