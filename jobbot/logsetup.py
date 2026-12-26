"""日誌設定：輸出前把 token、密碼等機密遮掉。

requests 連線失敗時，錯誤訊息和 traceback 會帶出完整網址；Telegram 的網址裡就有 bot token。
"""
from __future__ import annotations

import logging
import os
import re

from . import config

MASK = "***"
SECRET_ENV = ("TG_BOT_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "ANTHROPIC_API_KEY", "IMAP_PASSWORD")
# 即使不是這個實例的設定值（例如別人的 token 被貼進錯誤訊息），格式對得上也遮
PATTERNS = [
    re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}"),        # Telegram bot token
    re.compile(r"xox[abposr]-[A-Za-z0-9-]{10,}"),     # Slack bot／user token
    re.compile(r"xapp-[A-Za-z0-9-]{10,}"),            # Slack app token
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),         # Anthropic API key
]


def _secrets() -> list[str]:
    vals = {getattr(config, k, "") or os.environ.get(k, "") for k in SECRET_ENV}
    return sorted((v for v in vals if len(v) >= 8), key=len, reverse=True)


def redact(text) -> str:
    text = str(text)
    for v in _secrets():
        text = text.replace(v, MASK)
    for p in PATTERNS:
        text = p.sub(MASK, text)
    return text


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup(level=logging.INFO) -> None:
    logging.basicConfig(level=level)
    fmt = RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    for h in logging.getLogger().handlers:
        h.setFormatter(fmt)
