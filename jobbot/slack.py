"""Slack（Socket Mode）：私訊 App 下指令、按鈕互動、主動推送。

三個環境變數（SLACK_BOT_TOKEN、SLACK_APP_TOKEN、SLACK_USER_ID）都設定才啟用。
內部訊息是 Telegram HTML、按鈕是 inline_keyboard（見 chat.py），這裡負責轉成 Slack 的 mrkdwn 與 Block Kit。
slack_sdk 延遲載入：只用 Telegram 的部署不需要安裝。
"""
from __future__ import annotations

import html
import json
import logging
import re

from . import config

log = logging.getLogger(__name__)

SECTION_MAX = 2900   # Slack section 文字上限 3000
BLOCKS_MAX = 50
ZWSP = "​"      # 粗體、斜體緊貼中文時 Slack 不會套用格式，前後加零寬空白
_client = None
_dm = None


def enabled() -> bool:
    return bool(config.SLACK_BOT_TOKEN and config.SLACK_APP_TOKEN and config.SLACK_USER_ID)


def client():
    global _client
    if _client is None:
        from slack_sdk import WebClient
        _client = WebClient(token=config.SLACK_BOT_TOKEN)
    return _client


def dm_channel() -> str:
    """App 與使用者的私訊頻道。"""
    global _dm
    if _dm is None:
        _dm = client().conversations_open(users=config.SLACK_USER_ID)["channel"]["id"]
    return _dm


# ---------- 格式轉換 ----------
def _strip_slash(s: str) -> str:
    # Slack 輸入框裡 / 開頭會被當成 slash command，所以指令範例拿掉斜線
    return re.sub(r"^/(?=[a-z_])", "", s)


def to_mrkdwn(s: str) -> str:
    """Telegram HTML → Slack mrkdwn。保留 &amp; &lt; &gt;（Slack 也用這三個跳脫）。"""
    s = re.sub(r'<a href="([^"]*)">(.*?)</a>',
               lambda m: f"<{m.group(1)}|{m.group(2).replace('|', '｜')}>", s, flags=re.S)
    s = re.sub(r"<pre>(.*?)</pre>", lambda m: f"```{m.group(1)}```", s, flags=re.S)
    s = re.sub(r"<code>(.*?)</code>", lambda m: f"`{_strip_slash(m.group(1))}`", s, flags=re.S)
    s = re.sub(r"<b>(.*?)</b>", lambda m: f"{ZWSP}*{m.group(1).strip()}*{ZWSP}", s, flags=re.S)
    s = re.sub(r"<i>(.*?)</i>", lambda m: f"{ZWSP}_{m.group(1).strip()}_{ZWSP}", s, flags=re.S)
    s = s.replace("&quot;", '"').replace("&#x27;", "'")
    # 文字中的 /指令 改成 `指令`（網址、連結、程式碼裡的斜線不動）
    s = re.sub(r"(?<![\w/:.<|`\-])/([a-z][a-z_]+)\b", r"`\1`", s)
    return s


def plain(s: str) -> str:
    """通知預覽用的純文字。"""
    s = re.sub(r'<a href="[^"]*">(.*?)</a>', r"\1", s, flags=re.S)
    return html.unescape(re.sub(r"<[^>]+>", "", s))


def from_slack(text: str) -> str:
    """使用者在 Slack 打的字：還原 Slack 自動加的連結標記與跳脫。"""
    text = re.sub(r"<((?:https?|mailto):[^|>]+)\|([^>]*)>",
                  lambda m: m.group(2) if m.group(1).startswith("mailto:") else m.group(1), text)
    text = re.sub(r"<((?:https?):[^>]+)>", r"\1", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("“", '"').replace("”", '"')


def _chunks(text: str, size: int = SECTION_MAX) -> list[str]:
    out, cur = [], ""
    for part in text.split("\n\n"):
        while len(part) > size:  # 單段太長：依行切
            cut = part.rfind("\n", 0, size)
            cut = cut if cut > 0 else size
            if cur:
                out.append(cur)
                cur = ""
            out.append(part[:cut])
            part = part[cut:].lstrip("\n")
        if cur and len(cur) + len(part) + 2 > size:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{part}" if cur else part
    if cur:
        out.append(cur)
    return [c for c in out if c.strip()]


def blocks(text: str, kb: dict | None = None) -> list[dict]:
    out = [{"type": "section", "text": {"type": "mrkdwn", "text": c}} for c in _chunks(to_mrkdwn(text))]
    for r, row in enumerate((kb or {}).get("inline_keyboard", [])):
        els = [{"type": "button", "text": {"type": "plain_text", "text": b["text"][:75], "emoji": True},
                "value": b["callback_data"], "action_id": f"b{r}_{c}"}
               for c, b in enumerate(row) if b.get("callback_data")]
        if els:
            out.append({"type": "actions", "block_id": f"kb{r}", "elements": els[:25]})
    return out[:BLOCKS_MAX]


def kb_from_blocks(blks: list[dict]) -> dict:
    rows = []
    for b in blks or []:
        if b.get("type") == "actions":
            row = [{"text": (e.get("text") or {}).get("text", ""), "callback_data": e.get("value", "")}
                   for e in b.get("elements", []) if e.get("type") == "button"]
            if row:
                rows.append(row)
    return {"inline_keyboard": rows}


# ---------- 收發 ----------
class SlackChat:
    platform = "slack"

    def __init__(self, channel: str):
        self.id = channel

    def send(self, text: str, reply_markup: dict | None = None, **_extra):
        if reply_markup and "inline_keyboard" not in reply_markup:
            reply_markup = None  # Telegram 專用的鍵盤（例如 force_reply）
        r = client().chat_postMessage(channel=self.id, text=plain(text)[:300] or " ",
                                      blocks=blocks(text, reply_markup), unfurl_links=False, unfurl_media=False)
        return {"message_id": r.get("ts")}

    def edit(self, ref, text: str, reply_markup: dict | None = None) -> None:
        client().chat_update(channel=self.id, ts=ref, text=plain(text)[:300] or " ", blocks=blocks(text, reply_markup))

    def edit_kb(self, ref, reply_markup: dict | None, text_blocks: list[dict] | None = None) -> None:
        keep = [b for b in (text_blocks or []) if b.get("type") != "actions"]
        new = [b for b in blocks("", reply_markup) if b.get("type") == "actions"]
        fallback = " ".join(plain((b.get("text") or {}).get("text", "")) for b in keep)[:300] or " "
        client().chat_update(channel=self.id, ts=ref, text=fallback, blocks=(keep + new)[:BLOCKS_MAX])

    def send_file(self, name: str, data: bytes, caption: str = "") -> None:
        client().files_upload_v2(channel=self.id, file=data, filename=name, title=name,
                                 initial_comment=to_mrkdwn(caption) if caption else None)


class SlackClick:
    """使用者按下 Slack 按鈕（block_actions）。"""
    platform = "slack"

    def __init__(self, payload: dict):
        action = (payload.get("actions") or [{}])[0]
        msg = payload.get("message") or {}
        channel = (payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get("channel_id")
        self.data = action.get("value") or ""
        self.chat = SlackChat(channel)
        self.ref = msg.get("ts") or (payload.get("container") or {}).get("message_ts")
        self.blocks = msg.get("blocks") or []
        self.kb = kb_from_blocks(self.blocks)
        self.user = (payload.get("user") or {}).get("id")
        self.trigger = payload.get("trigger_id")

    def answer(self, text: str = "", info: bool = False, alert: bool = False) -> None:
        # Slack 沒有點擊提示，只對使用者顯示一則暫時訊息；純資訊（例如展開時的職稱）就略過
        if text and not info:
            client().chat_postEphemeral(channel=self.chat.id, user=self.user, text=to_mrkdwn(text))

    def edit(self, text: str, reply_markup: dict | None = None) -> None:
        self.chat.edit(self.ref, text, reply_markup)

    def edit_kb(self, reply_markup: dict | None) -> None:
        self.chat.edit_kb(self.ref, reply_markup, self.blocks)

    def prompt(self, text: str, placeholder: str, key: str):
        """Slack：開一個輸入視窗；送出時 bot 收到 view_submission，private_metadata 帶回 key 與頻道。"""
        client().views_open(trigger_id=self.trigger, view={
            "type": "modal", "callback_id": "prompt",
            "private_metadata": json.dumps({"key": key, "ch": self.chat.id}),
            "title": {"type": "plain_text", "text": "輸入備註"},
            "submit": {"type": "plain_text", "text": "儲存"},
            "close": {"type": "plain_text", "text": "取消"},
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn", "text": to_mrkdwn(text)}},
                {"type": "input", "block_id": "prompt", "label": {"type": "plain_text", "text": "內容"},
                 "element": {"type": "plain_text_input", "action_id": "text", "multiline": True,
                             "placeholder": {"type": "plain_text", "text": placeholder[:150]}}},
            ],
        })
        return None


def prompt_result(payload: dict) -> tuple[str, str, str]:
    """view_submission → (key, 頻道, 輸入內容)"""
    view = payload.get("view") or {}
    meta = json.loads(view.get("private_metadata") or "{}")
    value = (((view.get("state") or {}).get("values") or {}).get("prompt") or {}).get("text", {}).get("value") or ""
    return meta.get("key", ""), meta.get("ch", ""), value


def start(inbox) -> object:
    """連上 Socket Mode；收到的事件立刻 ack，交給 bot 主執行緒處理（放進 inbox 佇列）。"""
    from slack_sdk.socket_mode import SocketModeClient
    from slack_sdk.socket_mode.response import SocketModeResponse

    sm = SocketModeClient(app_token=config.SLACK_APP_TOKEN, web_client=client())

    def on_request(c, req):
        c.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
        inbox.put(("slack", req.type, req.payload))

    sm.socket_mode_request_listeners.append(on_request)
    sm.connect()
    log.info("Slack Socket Mode 已連線")
    return sm
