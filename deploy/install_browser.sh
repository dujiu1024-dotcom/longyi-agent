#!/usr/bin/env bash
# 安装服务器端 Playwright Chromium（走国内镜像，避免 cdn.playwright.dev 超时）。
set -uo pipefail

echo "== 清理旧的下载进程 =="
for p in $(pgrep -f 'playwright.*install' || true); do
  [ "$p" = "$$" ] && continue
  sudo kill "$p" 2>/dev/null || true
done
sleep 2

echo "== 安装 Chromium（npmmirror 镜像） =="
sudo -u agent env PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright \
  /opt/agent/.venv/bin/playwright install chromium

echo "== 安装系统依赖 =="
sudo /opt/agent/.venv/bin/playwright install-deps chromium

echo "== 完成 =="
sudo ls /var/lib/agent/.cache/ms-playwright 2>/dev/null || true
