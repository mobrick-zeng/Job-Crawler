"""對話平台的共用介面：bot 的指令與按鈕邏輯只透過這裡收發，Telegram 和 Slack 各自實作。

內部訊息格式一律是 Telegram HTML（<b>、<i>、<code>、<pre>、<a href>），
按鈕一律是 Telegram 的 inline_keyboard：{"inline_keyboard": [[{"text", "callback_data"}, …], …]}。
Slack 端在送出前轉成 mrkdwn 與 Block Kit，收到點擊時再轉回來。
"""
from __future__ import annotations

from . import telegram


class TgChat:
    platform = "tg"

    def __init__(self, chat_id):
        self.id = str(chat_id)

    def send(self, text: str, reply_markup: dict | None = None, **extra):
        if reply_markup:
            extra["reply_markup"] = reply_markup
        return telegram.send(text, self.id, **extra)

    def edit(self, ref, text: str, reply_markup: dict | None = None) -> None:
        try:
            telegram.call("editMessageText", chat_id=self.id, message_id=ref, text=text, parse_mode="HTML",
                          disable_web_page_preview=True, reply_markup=reply_markup or {"inline_keyboard": []})
        except RuntimeError:  # 內容沒變等情況，Telegram 會回錯誤，忽略
            pass

    def edit_kb(self, ref, reply_markup: dict | None) -> None:
        try:
            telegram.call("editMessageReplyMarkup", chat_id=self.id, message_id=ref,
                          reply_markup=reply_markup or {"inline_keyboard": []})
        except RuntimeError:
            pass

    def send_file(self, name: str, data: bytes, caption: str = "") -> None:
        telegram.send_document(name, data, caption, self.id)


class TgClick:
    """使用者按下 Telegram inline 按鈕。"""
    platform = "tg"

    def __init__(self, cq: dict):
        msg = cq.get("message") or {}
        self.id = cq.get("id")
        self.data = cq.get("data") or ""
        self.chat = TgChat((msg.get("chat") or {}).get("id"))
        self.ref = msg.get("message_id")
        self.kb = msg.get("reply_markup") or {}

    def answer(self, text: str = "", info: bool = False, alert: bool = False) -> None:
        """回應點擊（Telegram 一定要回，否則按鈕會一直轉圈）。info=True 表示只是補充資訊，Slack 會略過。"""
        params = {"text": text[:200]} if text else {}
        if alert:
            params["show_alert"] = True
        telegram.call("answerCallbackQuery", callback_query_id=self.id, **params)

    def edit(self, text: str, reply_markup: dict | None = None) -> None:
        self.chat.edit(self.ref, text, reply_markup)

    def edit_kb(self, reply_markup: dict | None) -> None:
        self.chat.edit_kb(self.ref, reply_markup)

    def prompt(self, text: str, placeholder: str, key: str):
        """請使用者輸入一段文字。Telegram：送一則要求回覆的訊息，回傳它的 id 讓 bot 對應回覆。"""
        sent = self.chat.send(text, reply_markup={"force_reply": True, "input_field_placeholder": placeholder})
        return str((sent or {}).get("message_id"))
