"""極簡 Telegram Bot API 用戶端（不用框架，省記憶體）。"""
from __future__ import annotations

import html
import logging

import requests

from . import config

log = logging.getLogger(__name__)
MAX_LEN = 4096


def esc(s) -> str:
    return html.escape(str(s or ""), quote=True)


def call(method: str, _timeout: int = 30, **params):
    if not config.TG_BOT_TOKEN:
        raise RuntimeError("未設定 TG_BOT_TOKEN")
    url = f"https://api.telegram.org/bot{config.TG_BOT_TOKEN}/{method}"
    r = requests.post(url, json=params, timeout=_timeout)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} 失敗：{data.get('description')}")
    return data["result"]


def send(text: str, chat_id: str | int | None = None, **extra):
    return call(
        "sendMessage",
        chat_id=chat_id or config.TG_CHAT_ID,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        **extra,
    )


def split_blocks(blocks: list[str], limit: int = MAX_LEN - 96) -> list[str]:
    """把多個區塊組成數則訊息，每則不超過長度上限，區塊不會被切開。"""
    msgs, cur = [], ""
    for b in blocks:
        if len(b) > limit:
            b = b[:limit]
        if cur and len(cur) + len(b) + 2 > limit:
            msgs.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        msgs.append(cur)
    return msgs
