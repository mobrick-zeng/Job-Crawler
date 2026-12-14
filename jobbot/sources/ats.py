"""官方招募系統監看：Lever / Greenhouse / Ashby 的公開職缺 API。

- 每隔 watch_hours 小時檢查一次，新職缺（標題符合 watch_filter）即時通知
- 推播過或已投遞的職缺從列表消失時，通知「已下架」
"""
from __future__ import annotations

import html as htmllib
import re
import time
from datetime import datetime

import requests

from .. import config, db
from ..models import Job
from ..process import merge_key, norm_url

API = {
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
}
URL_PATTERNS = [
    ("lever", re.compile(r"jobs\.lever\.co/([^/?#]+)", re.I)),
    ("lever", re.compile(r"api\.lever\.co/v0/postings/([^/?#]+)", re.I)),
    ("greenhouse", re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([^/?#&]+)", re.I)),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([^/?#]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I)),
]
LABELS = {"lever": "Lever", "greenhouse": "Greenhouse", "ashby": "Ashby"}
LEVER_INTERVAL = {"per-year-salary": "yearly", "per-month-salary": "monthly",
                  "per-hour-wage": "hourly", "per-day-wage": "daily", "per-week-salary": "weekly"}
WORKPLACE = {"remote": "full", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite"}
_TAG = re.compile(r"<[^>]+>")


def parse_watch_arg(text: str) -> tuple[str, str] | None:
    """接受網址（jobs.lever.co/certik）或「lever certik」。"""
    text = text.strip()
    for ats, pat in URL_PATTERNS:
        m = pat.search(text)
        if m:
            return ats, m.group(1)
    parts = text.split()
    if len(parts) >= 2 and parts[0].lower() in API:
        return parts[0].lower(), parts[1]
    return None


def _html_to_text(s: str) -> str:
    s = htmllib.unescape(s or "")
    s = re.sub(r"<br\s*/?>|</p>|</li>|</h\d>", "\n", s, flags=re.I)
    s = htmllib.unescape(_TAG.sub("", s))
    return "\n".join(x.strip() for x in s.splitlines() if x.strip())


def _date(v):
    if isinstance(v, (int, float)) and v > 1e9:
        return datetime.fromtimestamp(v / 1000 if v > 1e12 else v).date()
    if isinstance(v, str) and len(v) >= 10:
        try:
            return datetime.fromisoformat(v[:10]).date()
        except ValueError:
            return None
    return None


def _remote_from_text(*texts: str) -> str:
    t = " ".join(texts).lower()
    if "hybrid" in t:
        return "hybrid"
    if "remote" in t:
        return "full"
    return "unknown"


def _get(url: str):
    r = requests.get(url, headers={"User-Agent": config.BOT_UA, "Accept": "application/json"}, timeout=30)
    r.raise_for_status()
    return r.json()


def fetch_board(entry: dict) -> list[Job]:
    ats, slug = entry["ats"], entry["slug"]
    name = entry.get("name") or slug
    board = f"{ats}:{slug}"
    data = _get(API[ats].format(slug=slug))
    out: list[Job] = []

    if ats == "lever":
        for p in data:
            cat = p.get("categories") or {}
            loc = cat.get("location") or ", ".join(cat.get("allLocations") or [])
            parts = [p.get("descriptionPlain") or ""]
            for lst in p.get("lists") or []:
                parts.append(f"{lst.get('text', '')}\n{_html_to_text(lst.get('content', ''))}")
            parts.append(p.get("additionalPlain") or "")
            sal = p.get("salaryRange") or {}
            interval = LEVER_INTERVAL.get(sal.get("interval", ""))
            wt = WORKPLACE.get(str(p.get("workplaceType") or "").lower())
            out.append(Job(
                source="ats", source_id=f"{board}:{p['id']}", title=p.get("text", "").strip(),
                company=name, url=p.get("hostedUrl", ""), location=loc,
                remote=wt or _remote_from_text(loc),
                salary_min=sal.get("min") if interval else None,
                salary_max=sal.get("max") if interval else None,
                salary_currency=sal.get("currency") or "USD", salary_interval=interval,
                posted=_date(p.get("createdAt")), description="\n".join(parts)[:6000],
            ))
    elif ats == "greenhouse":
        for p in data.get("jobs", []):
            loc = (p.get("location") or {}).get("name", "")
            desc = _html_to_text(p.get("content", ""))
            out.append(Job(
                source="ats", source_id=f"{board}:{p['id']}", title=p.get("title", "").strip(),
                company=name, url=p.get("absolute_url", ""), location=loc,
                remote=_remote_from_text(loc, p.get("title", "")),
                posted=_date(p.get("first_published") or p.get("updated_at")), description=desc[:6000],
            ))
    elif ats == "ashby":
        for p in data.get("jobs", []):
            if p.get("isListed") is False:
                continue
            locs = [p.get("location") or ""] + [
                (x.get("location") if isinstance(x, dict) else str(x)) for x in p.get("secondaryLocations") or []
            ]
            wt = WORKPLACE.get(str(p.get("workplaceType") or "").lower())
            if not wt and p.get("isRemote"):
                wt = "full"
            comp = (p.get("compensation") or {}).get("scrapeableCompensationSalarySummary") or ""
            out.append(Job(
                source="ats", source_id=f"{board}:{p['id']}", title=(p.get("title") or "").strip(),
                company=name, url=p.get("jobUrl", ""), location=", ".join(x for x in locs if x)[:120],
                remote=wt or "unknown", salary_note=comp,
                posted=_date(p.get("publishedAt")), description=(p.get("descriptionPlain") or "")[:6000],
            ))
    return out


def relevant(job: Job, words: list[str]) -> bool:
    t = job.title.lower()
    return not words or any(w.lower() in t for w in words)


def check(settings: dict, conn, dry: bool = False, include_first: bool = True):
    """回傳 (目前開著且符合標題過濾的職缺, 錯誤, 已下架[(company, title, url)])。

    是否通知過由 seen 表判斷（run.pipeline），這裡不篩，所以超過上限沒推的職缺下次還會再處理。
    include_first=False 時，第一次看到的公司只建立基準、不回傳（沒有評分時避免一次推幾百筆）。
    """
    new_jobs, errors, closed = [], [], []
    now = int(time.time())
    for entry in settings["watch"]:
        board = f"{entry['ats']}:{entry['slug']}"
        try:
            all_jobs = fetch_board(entry)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{entry.get('name') or entry['slug']}：{type(e).__name__}: {str(e)[:100]}")
            continue
        rel = [j for j in all_jobs if relevant(j, settings["watch_filter"])]
        first = conn.execute("SELECT 1 FROM ats_jobs WHERE board=? LIMIT 1", (board,)).fetchone() is None
        if include_first or not first:
            new_jobs.extend(rel)
        if dry:
            continue
        conn.executemany(
            "INSERT INTO ats_jobs(uid, board, company, title, url, first_seen, last_seen) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(uid) DO UPDATE SET last_seen=excluded.last_seen, closed=0",
            [(j.uid, board, j.company, j.title, j.url, now, now) for j in rel],
        )
        # 還開著的職缺刷新紀錄時間：要等下架後才開始 120 天倒數，避免長期開著的職缺被重推
        db.touch(conn, [k for j in rel for k in (j.uid, merge_key(j))], [j.uid for j in rel])
        present = {j.uid for j in all_jobs}
        rows = conn.execute(
            "SELECT uid, company, title, url, notified FROM ats_jobs WHERE board=? AND closed=0", (board,)
        ).fetchall()
        applied_urls = {norm_url(r[0]) for r in conn.execute("SELECT url FROM applied")}
        for uid, company, title, url, notified in rows:
            if uid not in present:
                conn.execute("UPDATE ats_jobs SET closed=1 WHERE uid=?", (uid,))
                if notified or norm_url(url) in applied_urls:
                    closed.append((company, title, url))
        conn.commit()
    return new_jobs, errors, closed


def mark_notified(conn, uids: list[str]) -> None:
    conn.executemany("UPDATE ats_jobs SET notified=1 WHERE uid=?", [(u,) for u in uids])
    conn.commit()
