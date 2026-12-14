"""打開 LinkedIn 公開職缺頁，補齊職稱、公司、地點與內文。

不登入；每次執行最多 config.LINKEDIN_DETAIL_MAX 筆，遇到 429 立刻停止。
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


def enrich(jobs: list[Job], limit: int | None = None) -> tuple[int, str]:
    """就地補齊資料。回傳 (成功筆數, 錯誤訊息)。"""
    limit = config.LINKEDIN_DETAIL_MAX if limit is None else limit
    todo = [j for j in jobs if j.source == "linkedin" and not j.description][: max(0, limit)]
    ok = 0
    s = requests.Session()
    s.headers.update({"User-Agent": config.BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"})
    for i, j in enumerate(todo):
        if i:
            time.sleep(random.uniform(2, 4))
        try:
            r = s.get(DETAIL_URL.format(id=j.source_id), timeout=20)
        except requests.RequestException as e:
            return ok, f"職缺頁讀取失敗：{e}"
        if r.status_code == 429:
            return ok, f"職缺頁被限流（429），已補 {ok}/{len(todo)} 筆"
        if r.status_code != 200:
            continue
        d = parse_detail(r.text)
        j.title = j.title or d["title"]
        j.company = j.company or d["company"]
        j.location = j.location or d["location"]
        j.description = d["description"][:6000]
        if d["description"]:
            ok += 1
    return ok, ""
