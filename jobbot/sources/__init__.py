"""來源註冊表。每日摘要用的來源各有 collect(settings) -> (jobs, 部分失敗訊息)。

官方職缺頁（ats）另外由 run.py 的 ats 模式處理，不在這裡。
"""
from __future__ import annotations

from . import cake, jobspy_src, linkedin_email, s104

SOURCES = {
    "104": s104.collect,
    "cake": cake.collect,
    "indeed": jobspy_src.collect_indeed,
    "linkedin": jobspy_src.collect_linkedin,
    "linkedin_email": linkedin_email.collect,
}

LABELS = {"104": "104", "cake": "Cake", "indeed": "Indeed", "linkedin": "LinkedIn",
          "linkedin_email": "LinkedIn 信", "ats": "官網"}
