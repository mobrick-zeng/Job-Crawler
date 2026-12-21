"""環境設定：從 .env 與環境變數讀取。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
# Slack（選填；三項都設定才啟用，與 Telegram 並用）
SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")   # xoxb-
SLACK_APP_TOKEN = os.environ.get("SLACK_APP_TOKEN", "")   # xapp-（Socket Mode）
SLACK_USER_ID = os.environ.get("SLACK_USER_ID", "")       # 只回應這個帳號
DB_PATH = ROOT / os.environ.get("DB_PATH", "data/jobbot.db")
TZ_NAME = os.environ.get("TZ_NAME", "Asia/Taipei")
# systemd 服務名稱（同一台機器跑多份時各自不同；由 install.sh 寫入 service 檔）
SERVICE_NAME = os.environ.get("SERVICE_NAME", "job-alert-bot")

# 個人化檔案（都在 data/，不進 git）
PROFILE_PATH = ROOT / os.environ.get("PROFILE_PATH", "data/profile.md")
SEED_PATH = ROOT / os.environ.get("SEED_PATH", "data/seed_settings.json")

# Claude 評分（ANTHROPIC_API_KEY 未設定時跳過評分）
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
SCORE_BATCH = 8            # 每次 API 呼叫評幾筆
SCORE_MAX_PER_RUN = 200    # 單次執行最多評幾筆（成本保護）

# LinkedIn Job Alert 信箱
IMAP_HOST = os.environ.get("IMAP_HOST", "imap.gmail.com")
IMAP_USER = os.environ.get("IMAP_USER", "")
IMAP_PASSWORD = os.environ.get("IMAP_PASSWORD", "")

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
USER_AGENT = BROWSER_UA
BOT_UA = "job-alert-bot/1.0"  # 官方招募系統 API 用

# 各來源最短抓取間隔（小時）；LinkedIn 一天一次就好
SOURCE_MIN_INTERVAL_HOURS = {"linkedin": 20}
LINKEDIN_DETAIL_MAX = 30   # 每次最多打開幾筆 LinkedIn 職缺頁抓內文
# LinkedIn 的 429 是逐筆、機率性的：等一下重試常會成功，某筆被擋也不代表後面都會被擋
LINKEDIN_RETRY_WAIT = 30   # 遇到 429 後等幾秒再重試一次（有 Retry-After 且不超過 120 秒時照它）
LINKEDIN_MAX_CONSEC_429 = 3  # 連續幾筆重試後仍 429 才判定被封鎖、停止
LINKEDIN_BACKOFF_BUDGET = 300  # 單次執行累計最多為 429 等待幾秒
PENDING_MARGIN = 2.0       # 僅依標題、分數在門檻下 2 分內的 LinkedIn 職缺，先保留待補內文重評
PENDING_DAYS = 7           # 待補內文最多保留幾天
PENDING_MAX = 80
PENDING_FILL_PER_ATS = 10  # 每次官網檢查順便補幾筆內文（錯開 LinkedIn 搜尋的時段）

DEFAULT_SETTINGS = {
    # 兩條線依職缺地點自動分流：地點在台灣且不是遠端 → 備案線；其他（海外、遠端）→ 主線
    # 主線：關鍵字 × 每個地區搜尋，另加台灣的遠端職缺（到班、混合、遠端都收）
    "main": {
        "keywords": [],
        "regions": [],
        "salary_min_year_twd": 0,
    },
    # 備案線：台灣到班，有職級字與年薪門檻
    "backup": {
        "keywords": [],
        "salary_min_year_twd": 1500000,
        "levels": ["senior", "sr", "lead", "head", "principal", "director", "vp",
                   "vice president", "chief", "資深", "主管", "總監", "協理", "處長", "副總", "高級"],
    },
    "exclude": [],          # 標題或公司含這些字就排除（例如現有客戶）
    "conflicts": [],        # 合作或競品廠商：不排除，只標註
    "interests": {"companies": [], "topics": []},  # 關注的企業與方向：標 💡，評分時酌量加分
    "include_unknown_salary": True,
    "score_min": 7.0,
    "sources": {"104": True, "cake": True, "indeed": True, "linkedin": True, "linkedin_email": True},
    "watch": [],            # [{"ats": "lever", "slug": "certik", "name": "CertiK"}]
    "watch_filter": [],     # 官方職缺頁的標題過濾字；空白 = 全部職缺都評分
    "watch_hours": 3,
    "time": "09:00",
    "max_items": 40,
    "max_age_days": 7,
    "labels": {"main": "🎯 主線", "backup": "🏠 備案線・台灣"},  # 推送訊息裡兩條線的標題
}
