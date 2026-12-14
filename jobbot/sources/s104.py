"""104 人力銀行：使用網站前端的 JSON 搜尋 API。

104 的 API 沒有公開文件，欄位可能變動；解析時盡量容錯。
部署後請先用 `python -m jobbot.run --source 104 --dry-run` 確認。
"""
from __future__ import annotations

from datetime import datetime

import requests

from .. import config
from ..models import Job

NEW_API = "https://www.104.com.tw/jobs/search/api/jobs"
OLD_API = "https://www.104.com.tw/jobs/search/list"

# 104 的薪資類型代碼
SALARY_TYPE = {50: "monthly", 60: "yearly", 30: "hourly", 40: "daily"}
REMOTE_TYPE = {1: "full", 2: "hybrid"}
PAGES = 2
PAGE_SIZE = 30


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": config.USER_AGENT,
        "Accept": "application/json",
        "Referer": "https://www.104.com.tw/jobs/search/",
    })
    return s


def _get_items(s: requests.Session, keyword: str, page: int, remote: str | None) -> list:
    params = {"keyword": keyword, "page": page, "pagesize": PAGE_SIZE, "order": 15, "jobsource": "index_s"}
    if remote:
        params["remoteWork"] = remote
    last_err: Exception | None = None
    for url in (NEW_API, OLD_API):
        try:
            r = s.get(url, params=params, timeout=20)
            r.raise_for_status()
            data = r.json().get("data")
            if isinstance(data, dict):
                data = data.get("list")
            if isinstance(data, list):
                return data
            last_err = ValueError(f"{url} 回傳格式無法辨識")
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise RuntimeError(f"104 API 失敗：{last_err}")


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _parse(item: dict, keyword: str) -> Job | None:
    link = item.get("link") or {}
    url = link.get("job") if isinstance(link, dict) else ""
    if url and url.startswith("//"):
        url = "https:" + url
    job_no = str(item.get("jobNo") or item.get("jobNoEncode") or url.rsplit("/", 1)[-1].split("?")[0])
    title = item.get("jobName") or ""
    if not title or not url:
        return None

    stype = _int(item.get("salaryType") or item.get("s10"))
    lo, hi = _int(item.get("salaryLow")), _int(item.get("salaryHigh"))
    interval = SALARY_TYPE.get(stype)
    note = ""
    if not interval or (lo == 0 and hi == 0):
        lo = hi = 0
        interval = None
        note = "面議"
    if hi >= 9999999:  # 104 用 9999999 表示「以上」
        hi = 0

    posted = None
    ad = str(item.get("appearDate") or "")
    if len(ad) == 8 and ad.isdigit():
        posted = datetime.strptime(ad, "%Y%m%d").date()

    return Job(
        source="104",
        source_id=job_no,
        title=title,
        company=item.get("custName") or "",
        url=url,
        location=item.get("jobAddrNoDesc") or item.get("jobAddress") or "",
        remote=REMOTE_TYPE.get(_int(item.get("remoteWorkType")), "onsite"),
        salary_min=lo or None,
        salary_max=hi or None,
        salary_currency="TWD",
        salary_interval=interval,
        salary_note=note,
        posted=posted,
        keyword=keyword,
        line="backup",
        description=str(item.get("description") or item.get("descWithoutHighlight") or "")[:3000],
    )


def fetch(keyword: str) -> list[Job]:
    s = _session()
    jobs: dict[str, Job] = {}
    for page in range(1, PAGES + 1):
        items = _get_items(s, keyword, page, None)
        for it in items:
            j = _parse(it, keyword)
            if j:
                jobs[j.uid] = j
        if len(items) < PAGE_SIZE:
            break
    return list(jobs.values())


def collect(settings: dict):
    """備案線：台灣到班，用備案線關鍵字搜尋。"""
    jobs, errors = {}, []
    for kw in settings["backup"]["keywords"]:
        try:
            for j in fetch(kw):
                jobs.setdefault(j.uid, j)
        except Exception as e:  # noqa: BLE001
            errors.append(f"「{kw}」{type(e).__name__}: {e}")
    return list(jobs.values()), errors
