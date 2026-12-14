from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Optional

# remote 欄位：full / hybrid / onsite / unknown
REMOTE_LABELS = {"full": "遠端", "hybrid": "混合", "onsite": "到班", "unknown": ""}
LINE_LABELS = {"main": "🎯 主線", "backup": "🏠 備案線・台灣"}  # 預設值；實際用 settings["labels"]

# 薪資週期 → 換算月薪的倍數
INTERVAL_TO_MONTH = {
    "monthly": 1.0,
    "yearly": 1 / 12,
    "weekly": 52 / 12,
    "daily": 22.0,
    "hourly": 176.0,
}


@dataclass
class Job:
    source: str                 # 104 / cake / indeed / linkedin / ats
    source_id: str
    title: str
    company: str
    url: str
    location: str = ""
    remote: str = "unknown"
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    salary_currency: str = "TWD"
    salary_interval: Optional[str] = None   # monthly/yearly/hourly...
    salary_note: str = ""                   # 例如「面議」
    posted: Optional[date] = None
    keyword: str = ""
    line: str = ""                          # main / backup；空字串 = 依地點判斷
    description: str = ""
    ref: str = ""                           # 來源內部用（例：官網職缺讀內文用的 id）
    # 換算後（由 salary.normalize 填入）
    month_twd_min: Optional[float] = None
    month_twd_max: Optional[float] = None
    # 標註
    visa: str = ""                          # "+原句" 提供簽證 / "-原句" 不提供
    conflicts: list = field(default_factory=list)
    interest: list = field(default_factory=list)   # 符合的關注企業／方向
    applied: str = ""                       # 已投過的日期
    # Claude 評分
    score: Optional[float] = None
    reason: str = ""
    basis: str = ""                         # 內文 / 標題
    # 合併後的其他來源連結 [(source, url)]，與被合併職缺的 key
    also: list = field(default_factory=list)
    dup_keys: list = field(default_factory=list)

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.source_id}"

    @property
    def has_salary(self) -> bool:
        return self.month_twd_min is not None or self.month_twd_max is not None
