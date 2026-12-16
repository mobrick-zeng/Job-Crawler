"""Indeed / LinkedIn：透過 JobSpy (python-jobspy)。

JobSpy 會載入 pandas，所以只在每日爬取的子程序裡 import，常駐 bot 不會載入。
查詢組合：
- 主線：主線關鍵字 × 每個主線地區（到班、混合、遠端都收），另加台灣的遠端職缺
- 備案線：備案線關鍵字 × 台灣
"""
from __future__ import annotations

import random
import re
import time
from datetime import date, datetime

from .. import config
from ..models import Job

HYBRID_RE = re.compile(r"hybrid|混合|部分遠端", re.I)
REMOTE_RE = re.compile(r"\bremote\b|遠端", re.I)
RESULTS_PER_QUERY = 25
MAX_AGE_HOURS = 72
HOME = "Taiwan"


def _clean(v):
    if v is None:
        return None
    try:
        import pandas as pd
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v


def _to_date(v):
    v = _clean(v)
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.fromisoformat(str(v)[:10]).date()
    except ValueError:
        return None


def linkedin_numeric_id(raw: str) -> str:
    m = re.search(r"(\d{6,})", raw or "")
    return m.group(1) if m else (raw or "")


def _row_to_job(row: dict, site: str, keyword: str, line: str, searched_remote: bool) -> Job | None:
    url = _clean(row.get("job_url"))
    title = _clean(row.get("title"))
    if not url or not title:
        return None
    wfh = str(_clean(row.get("work_from_home_type")) or "").lower()
    text = f"{title} {_clean(row.get('location')) or ''} {wfh}"
    if HYBRID_RE.search(text):
        remote = "hybrid"
    elif _clean(row.get("is_remote")) or searched_remote or REMOTE_RE.search(text):
        remote = "full"
    else:
        remote = "unknown"
    lo, hi = _clean(row.get("min_amount")), _clean(row.get("max_amount"))
    interval = _clean(row.get("interval"))
    raw_id = str(_clean(row.get("id")) or url)
    return Job(
        source=site,
        source_id=linkedin_numeric_id(raw_id) if site == "linkedin" else raw_id,
        title=str(title).strip(),
        company=str(_clean(row.get("company")) or ""),
        url=str(url),
        location=str(_clean(row.get("location")) or ""),
        remote=remote,
        salary_min=float(lo) if lo else None,
        salary_max=float(hi) if hi else None,
        salary_currency=str(_clean(row.get("currency")) or "USD"),
        salary_interval=str(interval).lower() if interval else None,
        posted=_to_date(row.get("date_posted")),
        keyword=keyword,
        line=line,
        description=str(_clean(row.get("description")) or "")[:6000],
    )


def queries(settings: dict):
    """產生 (keyword, region, is_remote, line)。"""
    for kw in settings["main"]["keywords"]:
        for region in settings["main"]["regions"]:
            yield kw, region, False, "main"
        yield kw, HOME, True, "main"
    for kw in settings["backup"]["keywords"]:
        yield kw, HOME, False, "backup"


def _search(scrape_jobs, kwargs):
    """執行一次查詢，回傳 (DataFrame 或 None, 錯誤訊息列表)。"""
    try:
        df = scrape_jobs(**kwargs)
    except Exception as e:  # noqa: BLE001
        return None, [str(e)[:120]]
    # JobSpy 1.5+ 不丟例外，而是把錯誤放在 df.attrs
    return df, [str(err)[:120] for err in (getattr(df, "attrs", {}) or {}).get("errors", {}).values()]


def _is_429(errs: list[str]) -> bool:
    return any("429" in e for e in errs)


def _collect(site: str, settings: dict):
    from jobspy import scrape_jobs  # 延遲載入（pandas 很吃記憶體）

    jobs: dict[str, Job] = {}
    errors: list[str] = []
    blocked: dict[str, int] = {}  # 重試後仍 429 的查詢數，依地區
    consec, waited, done = 0, 0.0, 0
    qs = list(queries(settings))
    for i, (kw, region, remote, line) in enumerate(qs):
        if i:
            time.sleep(random.uniform(3, 7))
        kwargs = dict(site_name=[site], search_term=kw, results_wanted=RESULTS_PER_QUERY, verbose=0)
        if site == "linkedin":
            kwargs.update(location=region, is_remote=remote, hours_old=MAX_AGE_HOURS)
        else:  # indeed：is_remote 與 hours_old 不能同時用；日期改由過濾處理
            kwargs.update(country_indeed=region.lower())
            if remote:
                kwargs["is_remote"] = True
            else:
                kwargs["hours_old"] = MAX_AGE_HOURS
        df, errs = _search(scrape_jobs, kwargs)
        dfs = [df]
        if site == "linkedin" and _is_429(errs) and waited + config.LINKEDIN_RETRY_WAIT <= config.LINKEDIN_BACKOFF_BUDGET:
            # LinkedIn 的 429 是機率性的，等一下重試這個查詢一次（第一次拿到的部分結果也保留）
            waited += config.LINKEDIN_RETRY_WAIT
            time.sleep(config.LINKEDIN_RETRY_WAIT)
            df, errs = _search(scrape_jobs, kwargs)
            dfs.append(df)
        done += 1
        if site == "linkedin" and _is_429(errs):
            consec += 1
            where = f"{region}（遠端）" if remote else region
            blocked[where] = blocked.get(where, 0) + 1
            errs = [e for e in errs if "429" not in e]  # 429 另外彙整成一行
        elif not errs:
            consec = 0
        errors += [f"{region}「{kw}」: {e}" for e in errs]
        for d in dfs:
            if d is None:
                continue
            for row in d.to_dict("records"):
                j = _row_to_job(row, site, kw, line, remote)
                if j:
                    jobs.setdefault(j.uid, j)
        if site == "linkedin" and consec >= config.LINKEDIN_MAX_CONSEC_429:
            break
    if blocked:
        n = sum(blocked.values())
        where = "、".join(f"{k}×{v}" if v > 1 else k for k, v in blocked.items())
        msg = f"搜尋被限流（429）：{n}/{done} 個查詢重試後仍被擋（{where}）"
        if done < len(qs):
            msg += f"；連續 {consec} 個被擋，其餘 {len(qs) - done} 個查詢這次略過"
        errors.insert(0, msg + "。搜尋涵蓋近 3 天，漏掉的職缺通常下次會補到")
    return list(jobs.values()), errors


def collect_indeed(settings: dict):
    return _collect("indeed", settings)


def collect_linkedin(settings: dict):
    return _collect("linkedin", settings)
