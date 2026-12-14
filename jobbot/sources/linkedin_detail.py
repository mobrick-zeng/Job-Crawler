"""打開 LinkedIn 公開職缺頁，補齊職稱、公司、地點與內文。

不登入；每次執行最多 config.LINKEDIN_DETAIL_MAX 筆。
LinkedIn 的 429 是逐筆、機率性的：遇到時等一下重試一次，仍失敗就跳過這筆、繼續下一筆；
連續好幾筆都失敗或等待時間用完才停止。
"""
from __future__ import annotations

import html as htmllib
import logging
import random
import re
import time

import requests

from .. import config
from ..models import Job

log = logging.getLogger(__name__)
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def _text(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", fragment, flags=re.I)
    s = htmllib.unescape(_TAG.sub("", s))
    lines = [_WS.sub(" ", x).strip() for x in s.splitlines()]
    return "\n".join(x for x in lines if x)


def _first(pattern: str, page: str) -> str:
    m = re.search(pattern, page, re.S | re.I)
    return _text(m.group(1)) if m else ""


def parse_detail(page: str) -> dict:
    return {
        "title": _first(r'class="[^"]*top-card-layout__title[^"]*"[^>]*>(.*?)</h\d>', page),
        "company": _first(r'class="[^"]*topcard__org-name-link[^"]*"[^>]*>(.*?)</a>', page)
        or _first(r'class="[^"]*topcard__flavor"[^>]*>(.*?)</span>', page),
        "location": _first(r'class="[^"]*topcard__flavor--bullet[^"]*"[^>]*>(.*?)</span>', page),
        "description": _first(r'class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>', page),
    }


def retry_wait(resp=None) -> float:
    """429 後要等幾秒：有合理的 Retry-After 就照它，否則用預設值。"""
    ra = (getattr(resp, "headers", None) or {}).get("Retry-After", "")
    if str(ra).isdigit() and 0 < int(ra) <= 120:
        return float(ra)
    return float(config.LINKEDIN_RETRY_WAIT)


def enrich(jobs: list[Job], limit: int | None = None) -> tuple[int, str]:
    """就地補齊資料。回傳 (成功筆數, 錯誤訊息)。"""
    limit = config.LINKEDIN_DETAIL_MAX if limit is None else limit
    todo = [j for j in jobs if j.source == "linkedin" and not j.description][: max(0, limit)]
    ok = skipped = consec = 0
    waited = 0.0
    stopped = ""
    s = requests.Session()
    s.headers.update({"User-Agent": config.BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"})
    for i, j in enumerate(todo):
        if i:
            time.sleep(random.uniform(2, 4))
        url = DETAIL_URL.format(id=j.source_id)
        try:
            r = s.get(url, timeout=20)
            if r.status_code == 429:
                wait = retry_wait(r)
                if waited + wait > config.LINKEDIN_BACKOFF_BUDGET:
                    stopped = "等待時間用完"
                    break
                waited += wait
                time.sleep(wait)
                r = s.get(url, timeout=20)
        except requests.RequestException as e:
            return ok, f"職缺頁讀取失敗：{e}"
        if r.status_code == 429:
            skipped += 1
            consec += 1
            if consec >= config.LINKEDIN_MAX_CONSEC_429:
                stopped = f"連續 {consec} 筆被擋"
                break
            continue
        consec = 0
        if r.status_code != 200:
            continue
        d = parse_detail(r.text)
        j.title = j.title or d["title"]
        j.company = j.company or d["company"]
        j.location = j.location or d["location"]
        j.description = d["description"][:6000]
        if d["description"]:
            ok += 1
    if not (skipped or stopped):
        return ok, ""
    msg = f"職缺頁限流（429），已補 {ok}/{len(todo)} 筆"
    if skipped:
        msg += f"，{skipped} 筆重試後仍被擋、已跳過"
    if stopped:
        msg += f"；{stopped}，其餘下次再補"
    return ok, msg
