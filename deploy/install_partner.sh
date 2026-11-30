#!/usr/bin/env bash
# 安装「硅基拍档」只读资料库与 partner 模块（幂等）。
# 不触碰 nginx:80、~/iterwave，不改 Atlas 默认对话与系统提示。
# 用法：bash install_partner.sh [SRC] [--no-restart]
set -euo pipefail

SRC="${1:-/tmp/agent-src}"
RESTART=1
for arg in "$@"; do
  [ "$arg" = "--no-restart" ] && RESTART=0
done

APP_DIR=/opt/agent
APP_USER=agent
VAULT_SRC="$SRC/vault"
VAULT_DIR="$APP_DIR/vault"

if [ ! -d "$SRC/partner" ]; then
  echo "缺少 $SRC/partner"
  exit 1
fi

# 1) partner 模块（只读资料库的独立代码）
sudo rm -rf "$APP_DIR/partner"
sudo cp -a "$SRC/partner" "$APP_DIR/partner"
sudo rm -rf "$APP_DIR/partner/__pycache__"
sudo chown -R "$APP_USER:$APP_USER" "$APP_DIR/partner"

# 2) worker 接线（可选：仅在调用方确认服务器版本一致时传入）
if [ -f "$SRC/worker/main.py" ]; then
  sudo cp -a "$SRC/worker/main.py" "$APP_DIR/worker/main.py"
  sudo chown "$APP_USER:$APP_USER" "$APP_DIR/worker/main.py"
fi

# 3) 资料库：root 所有，目录 755、文件 644（worker 的 ProtectSystem=strict 保证只读）
if [ -d "$VAULT_SRC" ]; then
  sudo install -d -o root -g root -m 755 "$VAULT_DIR"
  for d in "$VAULT_SRC"/*/; do
    [ -d "$d" ] || continue
    name=$(basename "$d")
    sudo rm -rf "$VAULT_DIR/$name"
    sudo cp -a "$d" "$VAULT_DIR/$name"
  done
  sudo chown -R root:root "$VAULT_DIR"
  sudo find "$VAULT_DIR" -type d -exec chmod 755 {} +
  sudo find "$VAULT_DIR" -type f -exec chmod 644 {} +
else
  echo "!! 未找到 $VAULT_SRC，资料库未更新"
fi

# 4) 忙则只装文件、不重启；空闲才重启（drain 由 worker 的 SIGTERM 处理）
if [ "$RESTART" -eq 0 ]; then
  echo "文件已安装；按 --no-restart 未重启 agent-worker"
  exit 0
fi
DB_PATH=$(sudo grep -E '^AGENT_DB=' /etc/agent/agent.env 2>/dev/null | cut -d= -f2- | tr -d '"' || true)
DB_PATH=${DB_PATH:-/var/lib/agent/agent.db}
BUSY="unknown"
if BUSY=$(sudo -u "$APP_USER" "$APP_DIR/.venv/bin/python" - "$DB_PATH" <<'PY' 2>/dev/null
import sqlite3
import sys

con = sqlite3.connect(sys.argv[1])
jobs = con.execute("select count(*) from jobs where status in ('queued','leased')").fetchone()[0]
tasks = con.execute("select count(*) from tasks where status = 'RUNNING'").fetchone()[0]
print(jobs + tasks)
PY
); then
  :
fi
if [ "$BUSY" != "0" ]; then
  echo "当前有 $BUSY 个排队/在跑作业（unknown=状态读不到），已安装文件但未重启 agent-worker"
  echo "等空闲后执行：sudo systemctl restart agent-worker"
  exit 0
fi
sudo systemctl restart agent-worker
sleep 2
systemctl --no-pager --lines=3 status agent-worker || true
echo "部署完成：/拍档 已接入只读资料库"
