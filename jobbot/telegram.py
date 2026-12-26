"""極簡 Telegram Bot API 用戶端（不用框架，省記憶體）。"""
from __future__ import annotations

import html
import logging

import requests

from . import config
from .logsetup import redact

log = logging.getLogger(__name__)
MAX_LEN = 4096


def esc(s) -> str:
    return html.escape(str(s or ""), quote=True)


def _http(verb: str, url: str, **kw) -> requests.Response:
    """連線錯誤的訊息裡有含 token 的網址：遮掉後重新拋出，不留原本的例外鏈"""
    try:
        return requests.request(verb, url, **kw)
    except requests.RequestException as e:
        raise RuntimeError(f"Telegram 連線失敗：{type(e).__name__}: {redact(e)}") from None


def call(method: str, _timeout: int = 30, **params):
    if not config.TG_BOT_TOKEN:
        raise RuntimeError("未設定 TG_BOT_TOKEN")
    url = f"https://api.telegram.org/bot{config.TG_BOT_TOKEN}/{method}"
    r = _http("POST", url, json=params, timeout=_timeout)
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


def send_document(filename: str, data: bytes, caption: str = "", chat_id: str | int | None = None):
    """傳檔案給使用者（Telegram bot 上傳上限 50 MB）。"""
    if not config.TG_BOT_TOKEN:
        raise RuntimeError("未設定 TG_BOT_TOKEN")
    url = f"https://api.telegram.org/bot{config.TG_BOT_TOKEN}/sendDocument"
    r = _http("POST", url, data={"chat_id": chat_id or config.TG_CHAT_ID, "caption": caption, "parse_mode": "HTML"},
                      files={"document": (filename, data, "text/csv")}, timeout=120)
    res = r.json()
    if not res.get("ok"):
        raise RuntimeError(f"Telegram sendDocument 失敗：{res.get('description')}")
    return res["result"]


def split_blocks(blocks: list[str], limit: int = MAX_LEN - 96) -> list[str]:
    """把多個區塊組成數則訊息，每則不超過長度上限，區塊不會被切開。"""
    return [text for text, _refs in split_groups([(b, None) for b in blocks], limit)]


def split_groups(blocks: list[tuple], limit: int = MAX_LEN - 96) -> list[tuple[str, list]]:
    """同 split_blocks，但每個區塊可附帶一個 ref（例如職缺代號），回傳 [(訊息, 這則包含的 refs)]。"""
    msgs, cur, refs = [], "", []
    for b, ref in blocks:
        if len(b) > limit:
            b = b[:limit]
        if cur and len(cur) + len(b) + 2 > limit:
            msgs.append((cur, refs))
            cur, refs = "", []
        cur = f"{cur}\n\n{b}" if cur else b
        if ref is not None:
            refs.append(ref)
    if cur:
        msgs.append((cur, refs))
    return msgs


def download(file_id: str, max_bytes: int) -> bytes:
    """下載使用者傳給 bot 的檔案（Telegram bot 最多可下載 20 MB）。"""
    info = call("getFile", file_id=file_id)
    if info.get("file_size", 0) > max_bytes:
        raise ValueError(f"檔案太大（上限 {max_bytes // 1024} KB）")
    url = f"https://api.telegram.org/file/bot{config.TG_BOT_TOKEN}/{info['file_path']}"
    r = _http("GET", url, timeout=30)
    if not r.ok:
        raise RuntimeError(f"Telegram 檔案下載失敗：HTTP {r.status_code}")
    if len(r.content) > max_bytes:
        raise ValueError(f"檔案太大（上限 {max_bytes // 1024} KB）")
    return r.content
