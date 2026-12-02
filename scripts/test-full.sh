#!/usr/bin/env bash
# test-full：全量测试 + 启动冒烟（T0–T4，发布批次/高风险改动前跑）。
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/python -m pytest tests/ -q
WQ_DB=/tmp/wq-test-full.db ./.venv/bin/python -c "
import subprocess, sys, time, urllib.request, json, os
p = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', '8123'],
                     env={**os.environ, 'WQ_DB': '/tmp/wq-test-full.db'})
try:
    for _ in range(30):
        time.sleep(0.5)
        try:
            d = json.load(urllib.request.urlopen('http://127.0.0.1:8123/api/health', timeout=2))
            assert d['ok'] is True and d['version'] == '0.1.0', d
            print('health ok:', d)
            break
        except Exception:
            pass
    else:
        raise SystemExit('health check failed')
finally:
    p.terminate()
"
rm -f /tmp/wq-test-full.db /tmp/wq-test-full.db-wal /tmp/wq-test-full.db-shm
