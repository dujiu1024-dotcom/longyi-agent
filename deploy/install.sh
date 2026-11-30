#!/usr/bin/env bash
# 部署 agent-api / agent-worker（幂等，可重复执行）。
# 不触碰 nginx:80、~/iterwave:8000，也不 reload nginx。
set -euo pipefail

SRC="${1:-/tmp/agent-src}"
APP_DIR=/opt/agent
APP_USER=agent

if ! id "$APP_USER" >/dev/null 2>&1; then
  sudo useradd -r -m -d /var/lib/agent -s /usr/sbin/nologin "$APP_USER"
fi
sudo install -d -o "$APP_USER" -g "$APP_USER" -m 755 "$APP_DIR" /var/lib/agent/artifacts

# 同步代码，保留 .venv 与运行期目录
for d in api core worker tools p0 memory browser config partner deploy; do
  sudo rm -rf "$APP_DIR/$d"
  sudo cp -a "$SRC/$d" "$APP_DIR/$d"
done
sudo cp -a "$SRC/requirements.txt" "$APP_DIR/requirements.txt"
sudo chown -R "$APP_USER:$APP_USER" "$APP_DIR"

# 拍档资料库保持 root 只读，避免被服务账户改写（只读接入见 partner/）
if [ -d "$APP_DIR/vault" ]; then
  sudo chown -R root:root "$APP_DIR/vault"
  sudo find "$APP_DIR/vault" -type d -exec chmod 755 {} +
  sudo find "$APP_DIR/vault" -type f -exec chmod 644 {} +
fi

# Python 虚拟环境（仅首次创建）
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  sudo -u "$APP_USER" python3.12 -m venv "$APP_DIR/.venv"
fi
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -q -U pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

# 环境变量（已存在则不动）
sudo install -d -o root -g root -m 755 /etc/agent
if [ ! -f /etc/agent/agent.env ]; then
  sudo install -o root -g root -m 600 "$APP_DIR/deploy/agent.env.example" /etc/agent/agent.env
  echo "!! 已生成 /etc/agent/agent.env 占位文件，请填入飞书与模型密钥后 systemctl restart agent-api agent-worker"
fi

# systemd 单元
sudo install -m 644 "$APP_DIR/deploy/systemd/agent-api.service" /etc/systemd/system/agent-api.service
sudo install -m 644 "$APP_DIR/deploy/systemd/agent-worker.service" /etc/systemd/system/agent-worker.service
sudo install -m 644 "$APP_DIR/deploy/systemd/agent-site.service" /etc/systemd/system/agent-site.service
sudo systemctl daemon-reload
sudo systemctl enable --now agent-api agent-worker agent-site

echo "部署完成：systemctl status agent-api agent-worker --no-pager"
