"""讀取專用 Gmail 裡的 LinkedIn Job Alert 信，取出職缺。

信是從主信箱用篩選器轉寄過來的，所以專用信箱裡只有 LinkedIn 職缺信。
這裡只取出 job id 與連結文字（通常是職稱）；公司、地點、內文由 linkedin_detail 補齊。
"""
from __future__ import annotations

import email
import imaplib
import re
from datetime import date, timedelta
from email.message import Message
from html.parser import HTMLParser

from .. import config, db
from ..models import Job

JOB_LINK = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\"']*-)?(\d{6,})", re.I)
SKIP_TEXT = re.compile(r"^(view job|apply|see all|view all|easy apply|查看|應徵)", re.I)
LOOKBACK_DAYS = 4


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cur: str | None = None
        self.buf: list[str] = []
        self.found: dict[str, list[str]] = {}   # job id -> 該連結的文字

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            m = JOB_LINK.search(dict(attrs).get("href") or "")
            self.cur = m.group(1) if m else None
            self.buf = []

    def handle_data(self, data):
        if self.cur:
            self.buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.cur:
            text = " ".join("".join(self.buf).split())
            self.found.setdefault(self.cur, [])
            if text:
                self.found[self.cur].append(text)
            self.cur = None


def _html_of(msg: Message) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    return ""


def parse_message(raw: bytes) -> list[Job]:
    msg = email.message_from_bytes(raw)
    p = _LinkParser()
    p.feed(_html_of(msg))
    jobs = []
    for jid, texts in p.found.items():
        title = next((t for t in texts if not SKIP_TEXT.match(t) and len(t) > 3), "")
        jobs.append(Job(
            source="linkedin", source_id=jid, title=title, company="",
            url=f"https://www.linkedin.com/jobs/view/{jid}/", keyword="job alert",
        ))
    return jobs


def collect(settings: dict, conn=None, dry: bool = False):
    if not (config.IMAP_USER and config.IMAP_PASSWORD):
        return [], ["未設定 IMAP_USER / IMAP_PASSWORD"]
    conn = conn or db.connect()
    state = db.kv_get(conn, "imap_state", {}) or {}
    since = (date.today() - timedelta(days=LOOKBACK_DAYS)).strftime("%d-%b-%Y")
    jobs: dict[str, Job] = {}
    with imaplib.IMAP4_SSL(config.IMAP_HOST) as im:
        im.login(config.IMAP_USER, config.IMAP_PASSWORD)
        im.select("INBOX")
        validity = (im.response("UIDVALIDITY")[1] or [b"0"])[0] or b"0"
        validity = validity.decode() if isinstance(validity, bytes) else str(validity)
        done = set(state.get("uids", [])) if state.get("validity") == validity else set()
        _, data = im.uid("search", None, "SINCE", since)
        uids = [u.decode() for u in (data[0] or b"").split()]
        new = [u for u in uids if u not in done]
        for uid in new:
            _, msg_data = im.uid("fetch", uid, "(BODY.PEEK[])")
            raw = next((x[1] for x in msg_data if isinstance(x, tuple)), b"")
            for j in parse_message(raw):
                jobs.setdefault(j.uid, j)
        if not dry:
            keep = sorted(done | set(new), key=int)[-2000:]
            db.kv_set(conn, "imap_state", {"validity": validity, "uids": keep})
    return list(jobs.values()), []
