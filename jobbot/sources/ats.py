"""官方招募系統監看：Lever / Greenhouse / Ashby / Workable / Oracle HCM 的公開職缺 API。

- 每隔 watch_hours 小時檢查一次，新職缺（標題符合 watch_filter）即時通知
- 推播過或已投遞的職缺從列表消失時，通知「已下架」
"""
from __future__ import annotations

import html as htmllib
import re
import time
from datetime import datetime
from urllib.parse import unquote

import requests

from .. import config, db
from ..models import Job
from ..process import merge_key, norm_url

API = {
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true",
    # Oracle HCM（銀行常用）：slug = 主機/站點[?地點]，例 xxxx.fa.em2.oraclecloud.com/siteName?location=Taiwan
    "oracle": "https://{host}/hcmRestApi/resources/latest/",
}
ORACLE_PAGE = 25
ORACLE_MAX_PAGES = 40
DETAIL_PER_RUN = 40  # 列表沒有內文的系統，每家每次最多讀幾筆內文；沒讀到的下次再處理
URL_PATTERNS = [
    ("lever", re.compile(r"jobs\.lever\.co/([^/?#]+)", re.I)),
    ("lever", re.compile(r"api\.lever\.co/v0/postings/([^/?#]+)", re.I)),
    ("greenhouse", re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([^/?#&]+)", re.I)),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([^/?#]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?:api/v1/widget/accounts/)?([^/?#]+)", re.I)),
    ("workable", re.compile(r"([a-z0-9-]+)\.workable\.com", re.I)),
    ("oracle", re.compile(r"([a-z0-9.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z_-]+/sites/([^/?#]+)", re.I)),
]
LABELS = {"lever": "Lever", "greenhouse": "Greenhouse", "ashby": "Ashby", "workable": "Workable", "oracle": "Oracle HCM"}
LEVER_INTERVAL = {"per-year-salary": "yearly", "per-month-salary": "monthly",
                  "per-hour-wage": "hourly", "per-day-wage": "daily", "per-week-salary": "weekly"}
WORKPLACE = {"remote": "full", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite"}
_TAG = re.compile(r"<[^>]+>")


_ORACLE_LOC = re.compile(r"[?&](locationId|location)=([^&#\s]+)", re.I)


def _oracle_loc_suffix(text: str) -> str:
    """Oracle 職缺頁先選國家後，網址會帶 location=…&locationId=…。
    優先用地點名稱：看得懂，而且程式會再依名稱過濾一次；沒有名稱才用 ID。"""
    found = {k.lower(): v for k, v in _ORACLE_LOC.findall(text)}
    if found.get("location"):
        return f"?location={unquote(found['location'].replace('+', ' ')).strip()}"
    if found.get("locationid", "").isdigit():
        return f"?locationId={found['locationid']}"
    return ""


def parse_watch_arg(text: str) -> tuple[str, str] | None:
    """接受網址（jobs.lever.co/certik）或「lever certik」。"""
    text = text.strip()
    for ats, pat in URL_PATTERNS:
        m = pat.search(text)
        if m and m.group(1).lower() not in ("apply", "www", "jobs"):
            slug = "/".join(m.groups())
            if ats == "oracle":
                slug += _oracle_loc_suffix(text)
            return ats, slug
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


def _oracle_parts(slug: str) -> tuple[str, str, str, str]:
    """回傳 (主機, 站點, finder 篩選片段, 地點名稱)。"""
    host, _, rest = slug.partition("/")
    site, _, query = rest.partition("?")
    key, _, val = query.partition("=")
    if key == "locationId" and val.isdigit():
        return host, site, f"locationId={val},", ""
    if key == "location" and val:
        return host, site, f'location="{val}",', val
    return host, site, "", ""


def _oracle_list(entry: dict) -> list[Job]:
    """只讀列表；內文由 oracle_details 另外補。"""
    host, site, filt, loc_name = _oracle_parts(entry["slug"])
    board = f"oracle:{entry['slug']}"
    name = entry.get("name") or site
    out, total = [], None
    for page in range(ORACLE_MAX_PAGES):
        url = (API["oracle"].format(host=host) + "recruitingCEJobRequisitions?onlyData=true"
               "&expand=requisitionList.secondaryLocations"
               f"&finder=findReqs;siteNumber={site},{filt}limit={ORACLE_PAGE},offset={page * ORACLE_PAGE},"
               "sortBy=POSTING_DATES_DESC")
        items = _get(url).get("items") or [{}]
        total = total if total is not None else (items[0].get("TotalJobsCount") or 0)
        reqs = items[0].get("requisitionList") or []
        for p in reqs:
            locs = [p.get("PrimaryLocation") or ""] + [x.get("Name", "") for x in p.get("secondaryLocations") or []]
            out.append(Job(
                source="ats", source_id=f"{board}:{p['Id']}", title=(p.get("Title") or "").strip(),
                company=name, url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{p['Id']}",
                location=" / ".join(dict.fromkeys(x for x in locs if x))[:120],
                remote=_remote_from_text(p.get("WorkplaceType") or ""), posted=_date(p.get("PostedDate")),
                ref=str(p["Id"]),
            ))
        if not reqs or (page + 1) * ORACLE_PAGE >= total:
            break
        time.sleep(0.5)
    if loc_name:
        # 對不到的地點名稱會被 Oracle 靜默忽略而回傳全部職缺，所以再過濾一次
        out = [j for j in out if loc_name.lower() in j.location.lower()]
    return out


def oracle_details(entry: dict, jobs: list[Job]) -> None:
    host, site, _, _ = _oracle_parts(entry["slug"])
    for i, j in enumerate(jobs):
        if i:
            time.sleep(0.5)
        url = (API["oracle"].format(host=host) + "recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
               f'&finder=ById;Id="{j.ref}",siteNumber={site}')
        d = (_get(url).get("items") or [{}])[0]
        parts = [d.get(k) or "" for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr",
                                          "ExternalQualificationsStr")]
        j.description = _html_to_text("\n".join(parts))[:6000] or "（無內文）"


DETAILS = {"oracle": oracle_details}


def fetch_board(entry: dict) -> list[Job]:
    ats, slug = entry["ats"], entry["slug"]
    if ats == "oracle":
        return _oracle_list(entry)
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
    elif ats == "workable":
        for p in data.get("jobs", []):
            loc = ", ".join(x for x in (p.get("city"), p.get("country")) if x)
            if not loc and p.get("locations"):
                loc = " / ".join(", ".join(x for x in (l.get("city"), l.get("country")) if x)
                                 for l in p["locations"] if isinstance(l, dict))
            out.append(Job(
                source="ats", source_id=f"{board}:{p.get('shortcode') or p.get('id')}",
                title=(p.get("title") or "").strip(), company=name,
                url=p.get("url") or p.get("shortlink") or f"https://apply.workable.com/{slug}/j/{p.get('shortcode')}/",
                location=loc[:120], remote="full" if p.get("telecommuting") else _remote_from_text(loc),
                posted=_date(p.get("published_on") or p.get("created_at")),
                description=_html_to_text(p.get("description") or "")[:6000],
            ))
    return out


_PROBE = {
    "lever": ("https://api.lever.co/v0/postings/{slug}?mode=json&limit=200", lambda d: len(d)),
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", lambda d: len(d.get("jobs", []))),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{slug}", lambda d: len(d.get("jobs", []))),
    "workable": ("https://apply.workable.com/api/v1/widget/accounts/{slug}", lambda d: len(d.get("jobs", []))),
}


def find_board(company: str) -> tuple[str, str, int] | None:
    """用公司名猜 Lever / Greenhouse / Ashby / Workable 的代號，找到有職缺的就回傳 (ats, slug, 職缺數)。"""
    words = re.findall(r"[a-z0-9]+", company.lower())
    if not words:
        return None
    slugs = list(dict.fromkeys(["".join(words), "-".join(words)]))
    for ats, (url, count) in _PROBE.items():
        for slug in slugs:
            try:
                r = requests.get(url.format(slug=slug), timeout=10,
                                 headers={"User-Agent": config.BOT_UA, "Accept": "application/json"})
                n = count(r.json()) if r.ok else 0
            except (requests.RequestException, ValueError, AttributeError):
                n = 0
            if n:
                return ats, slug, n
    return None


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
            if entry["ats"] in DETAILS:
                # 列表沒有內文：只替還沒通知過的讀內文，一次最多 DETAIL_PER_RUN 筆，其餘下次再處理
                todo = [j for j in rel if dry or not db.is_seen(conn, [j.uid])][:DETAIL_PER_RUN]
                try:
                    DETAILS[entry["ats"]](entry, todo)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{entry.get('name') or entry['slug']} 內文：{type(e).__name__}: {str(e)[:100]}")
                new_jobs.extend(j for j in todo if j.description)
            else:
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
