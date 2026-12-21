"""主動推送（日報、官網通知、異常提醒）：送到所有已設定的平台。"""
from __future__ import annotations

import logging

from . import config, slack
from .chat import TgChat

log = logging.getLogger(__name__)


def targets() -> list:
    out = []
    if config.TG_BOT_TOKEN and config.TG_CHAT_ID:
        out.append(TgChat(config.TG_CHAT_ID))
    if slack.enabled():
        try:
            out.append(slack.SlackChat(slack.dm_channel()))
        except Exception:  # noqa: BLE001
            log.exception("Slack 私訊頻道開啟失敗")
    return out


def broadcast(text: str, reply_markup: dict | None = None) -> None:
    """每個平台各送一次；某個平台失敗不影響其他平台，全部失敗才拋出錯誤。"""
    chats, errors = targets(), []
    for c in chats:
        try:
            c.send(text, reply_markup=reply_markup)
        except Exception as e:  # noqa: BLE001
            log.exception("推送到 %s 失敗", c.platform)
            errors.append(e)
    if not chats:
        raise RuntimeError("沒有可推送的平台（Telegram 或 Slack 都未設定）")
    if len(errors) == len(chats):
        raise errors[0]
