"""薪資換算：統一成台幣月薪。"""
from __future__ import annotations

import logging
import time

import requests

from . import db
from .models import INTERVAL_TO_MONTH, Job

log = logging.getLogger(__name__)

# 抓不到匯率時的備用值（1 單位外幣 = ? 台幣）
FALLBACK_TWD_PER_UNIT = {
    "TWD": 1.0, "USD": 32.0, "SGD": 24.0, "HKD": 4.1, "JPY": 0.21,
    "AUD": 21.0, "EUR": 35.0, "GBP": 41.0, "CNY": 4.4, "MYR": 7.2,
    "KRW": 0.023, "INR": 0.38, "PHP": 0.56, "NZD": 19.0, "THB": 0.93,
}


def get_rates(conn) -> dict:
    """回傳 {幣別: 1 單位等於多少台幣}，每天更新一次。"""
    cached = db.kv_get(conn, "fx")
    if cached and time.time() - cached.get("ts", 0) < 86400:
        return cached["rates"]
    try:
        r = requests.get("https://open.er-api.com/v6/latest/TWD", timeout=15)
        r.raise_for_status()
        per_twd = r.json()["rates"]  # 1 TWD = x 外幣
        rates = {c: 1 / v for c, v in per_twd.items() if v}
        db.kv_set(conn, "fx", {"ts": time.time(), "rates": rates})
        return rates
    except Exception as e:  # noqa: BLE001
        log.warning("匯率取得失敗，沿用舊值：%s", e)
        if cached:
            return cached["rates"]
        return dict(FALLBACK_TWD_PER_UNIT)


def normalize(job: Job, rates: dict) -> None:
    if job.salary_min is None and job.salary_max is None:
        return
    mult = INTERVAL_TO_MONTH.get(job.salary_interval or "", None)
    if mult is None:
        return
    cur = (job.salary_currency or "TWD").upper()
    fx = rates.get(cur) or FALLBACK_TWD_PER_UNIT.get(cur)
    if not fx:
        return
    if job.salary_min is not None:
        job.month_twd_min = job.salary_min * mult * fx
    if job.salary_max is not None:
        job.month_twd_max = job.salary_max * mult * fx


def fmt_twd(v: float) -> str:
    if v >= 10000:
        return f"{v / 10000:.1f}萬".replace(".0萬", "萬")
    return f"{v:,.0f}"


def describe(job: Job) -> str:
    """摘要中顯示的薪資文字。"""
    if not job.has_salary:
        if job.salary_note == "面議":
            return "薪資面議"
        if job.salary_note:
            return f"{job.salary_note}（未換算）"
        return "薪資未提供"
    lo, hi = job.month_twd_min, job.month_twd_max
    if lo and hi and abs(hi - lo) > 1:
        s = f"NT${fmt_twd(lo)}–{fmt_twd(hi)}/月・年 {fmt_twd(lo * 12)}–{fmt_twd(hi * 12)}"
    else:
        v = lo or hi
        s = f"NT${fmt_twd(v)}{'+' if lo and not hi else ''}/月・年 {fmt_twd(v * 12)}"
    if (job.salary_currency or "TWD").upper() != "TWD":
        s += f"・原 {job.salary_currency}"
    return s
