#!/usr/bin/env bash
# Install 错题轻记 on Debian 13 (run as root). Idempotent.
# 对照 fund-valuation install.sh：同一格式——建 venv、装依赖、写 systemd 服务、重启、健康检查。
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

apt-get update -y
apt-get install -y python3 python3-venv python3-pip

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

cp systemd/wrong-question.service /etc/systemd/system/wrong-question.service
systemctl daemon-reload
systemctl enable wrong-question
systemctl restart wrong-question
sleep 2
systemctl --no-pager status wrong-question || true
echo
echo "Service listening on 127.0.0.1:8100. Put Nginx in front for public HTTPS access."
echo "Quick check: curl -s http://127.0.0.1:8100/api/health"
