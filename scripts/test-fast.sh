#!/usr/bin/env bash
# test-fast：T0+T1 快速检查（工作手册常用组合）。
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/python -m pytest tests/ -q
