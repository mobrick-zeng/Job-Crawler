#!/usr/bin/env bash
# 在 OCI（Ubuntu 24.04）上安裝：
#   bash deploy/install.sh          → 服務名稱 job-alert-bot
#   bash deploy/install.sh alice    → 服務名稱 job-alert-bot-alice（同一台機器跑第二份時用）
# 每一份都要放在自己的資料夾（各自的 .env 與 data/），例如 ~/job-alert-bot-alice
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"

NAME="job-alert-bot"
if [ $# -ge 1 ] && [ -n "$1" ]; then
  if ! [[ "$1" =~ ^[a-z0-9][a-z0-9-]{0,30}$ ]]; then
    echo "實例名稱只能用小寫英數字和 -，例如：bash deploy/install.sh alice" >&2
    exit 1
  fi
  NAME="job-alert-bot-$1"
fi

# 避免用同一個服務名稱蓋掉另一個資料夾的服務
UNIT="/etc/systemd/system/$NAME.service"
if [ -f "$UNIT" ] && ! grep -q "WorkingDirectory=$DIR\$" "$UNIT"; then
  echo "服務 $NAME 已經指向其他資料夾：" >&2
  grep WorkingDirectory "$UNIT" >&2
  echo "要在同一台機器跑第二份，請指定不同的實例名稱，例如：bash deploy/install.sh alice" >&2
  exit 1
fi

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

sed -e "s#__USER__#$USER#g" -e "s#__DIR__#$DIR#g" -e "s#__NAME__#$NAME#g" deploy/job-alert-bot.service \
  | sudo tee "$UNIT" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now "$NAME"
sudo systemctl restart "$NAME"
echo "完成。查看狀態：systemctl status $NAME；日誌：journalctl -u $NAME -f"
