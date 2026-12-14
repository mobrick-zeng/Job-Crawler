"""Cake (cake.me)：解析職缺搜尋頁裡 Next.js 的 __NEXT_DATA__ JSON。

頁面結構沒有公開保證，所以用「走訪整個 JSON、找出長得像職缺的物件」的方式容錯。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import quote

import requests

from .. import config
from ..models import Job

SEARCH_URL = "https://www.cake.me/jobs/{kw}"
NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

SALARY_TYPE = {
    "per_month": "monthly", "per_year": "yearly", "per_hour": "hourly",
    "per_day": "daily", "month": "monthly", "year": "yearly", "hour": "hourly",
}
REMOTE_MAP = {
    "full_remote_work": "full", "fully_remote": "full",
    "partial_remote_work": "hybrid", "hybrid": "hybrid",
    "no_remote_work": "onsite", "onsite": "onsite",
}
REMOTE_TEXT_FULL = re.compile(r"full[\s_-]?remote|fully remote|完全遠端|全遠端|100%\s*遠端", re.I)
REMOTE_TEXT_HYBRID = re.compile(r"hybrid|partial[\s_-]?remote|混合|部分遠端|彈性遠端", re.I)


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def _looks_like_job(d: dict) -> bool:
    return (
        isinstance(d.get("title"), str)
        and isinstance(d.get("path"), str)
        and isinstance(d.get("page"), dict)
        and isinstance(d["page"].get("path"), str)
    )


def _num(v):
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _remote(d: dict) -> str:
    for key in ("remote", "remote_work_type", "remote_type"):
        v = d.get(key)
        if isinstance(v, str) and v in REMOTE_MAP:
            return REMOTE_MAP[v]
    text = " ".join(str(d.get(k, "")) for k in ("title", "remote", "tags"))
    if REMOTE_TEXT_FULL.search(text):
        return "full"
    if REMOTE_TEXT_HYBRID.search(text):
        return "hybrid"
    return "unknown"


def _location(d: dict) -> str:
    for key in ("location_list", "locations"):
        v = d.get(key)
        if isinstance(v, list) and v:
            return ", ".join(str(x if isinstance(x, str) else x.get("name", "")) for x in v[:2])
    return str(d.get("location") or "")


def _posted(d: dict):
    for key in ("content_updated_at", "published_at", "created_at", "updated_at"):
        v = d.get(key)
        if isinstance(v, str) and len(v) >= 10:
            try:
                return datetime.fromisoformat(v[:10]).date()
            except ValueError:
                pass
        if isinstance(v, (int, float)) and v > 1e9:
            return datetime.fromtimestamp(v / 1000 if v > 1e12 else v).date()
    return None


def parse_html(html: str, keyword: str) -> list[Job]:
    m = NEXT_DATA_RE.search(html)
    if not m:
        raise RuntimeError("Cake 頁面找不到 __NEXT_DATA__（格式可能已改變）")
    data = json.loads(m.group(1))
    jobs: dict[str, Job] = {}
    for d in _walk(data):
        if not _looks_like_job(d):
            continue
        page = d["page"]
        url = f"https://www.cake.me/companies/{page['path']}/jobs/{d['path']}"
        stype = SALARY_TYPE.get(str(d.get("salary_type") or "").lower())
        lo, hi = _num(d.get("salary_min")), _num(d.get("salary_max"))
        j = Job(
            source="cake",
            source_id=f"{page['path']}/{d['path']}",
            title=d["title"].strip(),
            company=str(page.get("name") or page["path"]),
            url=url,
            location=_location(d),
            remote=_remote(d),
            salary_min=lo if stype else None,
            salary_max=hi if stype else None,
            salary_currency=str(d.get("salary_currency") or "TWD").upper(),
            salary_interval=stype,
            posted=_posted(d),
            keyword=keyword,
            line="backup",
            description=str(d.get("description_plain_text") or d.get("description") or "")[:3000],
        )
        jobs[j.uid] = j
    return list(jobs.values())


def fetch(keyword: str) -> list[Job]:
    r = requests.get(
        SEARCH_URL.format(kw=quote(keyword)),
        params={"order": "latest"},
        headers={"User-Agent": config.USER_AGENT, "Accept": "text/html"},
        timeout=25,
    )
    r.raise_for_status()
    return parse_html(r.text, keyword)


def collect(settings: dict):
    """備案線：台灣，用備案線關鍵字搜尋。"""
    jobs, errors = {}, []
    for kw in settings["backup"]["keywords"]:
        try:
            for j in fetch(kw):
                jobs.setdefault(j.uid, j)
        except Exception as e:  # noqa: BLE001
            errors.append(f"「{kw}」{type(e).__name__}: {e}")
    return list(jobs.values()), errors
