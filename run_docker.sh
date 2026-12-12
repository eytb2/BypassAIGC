#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
umask 077
if [[ ! -f package/.env ]]; then
    echo "请先创建并填写 package/.env，路径必须是普通文件" >&2
    exit 1
fi
if [[ -e package/ai_polish.db && ! -f package/ai_polish.db ]]; then
    echo "package/ai_polish.db 必须是普通文件" >&2
    exit 1
fi
mkdir -p data
touch package/ai_polish.db
docker compose up -d --build --wait
echo "服务已启动 http://localhost:9800"
