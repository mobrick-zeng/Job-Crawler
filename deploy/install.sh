#!/usr/bin/env bash
# 在 OCI（Ubuntu 24.04）上安裝：bash deploy/install.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"

if ! python3 -m venv --help >/dev/null 2>&1 || ! python3 -c "import ensurepip" 2>/dev/null; then
  sudo apt-get update && sudo apt-get install -y python3-venv
fi
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "已建立 .env，請先填入 TG_BOT_TOKEN 再重新執行本腳本"
  exit 0
fi

mkdir -p data
[ -f data/profile.md ] || echo "提醒：沒有 data/profile.md，Claude 評分不會啟用（範本：deploy/profile.example.md）"
[ -f data/seed_settings.json ] || echo "提醒：沒有 data/seed_settings.json，初始設定會是空的（範本：deploy/seed_settings.example.json）"

sed -e "s#__USER__#$USER#g" -e "s#__DIR__#$DIR#g" deploy/job-alert-bot.service \
  | sudo tee /etc/systemd/system/job-alert-bot.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now job-alert-bot
sudo systemctl restart job-alert-bot
echo "完成。查看狀態：systemctl status job-alert-bot；日誌：journalctl -u job-alert-bot -f"
