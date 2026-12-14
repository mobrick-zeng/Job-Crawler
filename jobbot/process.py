"""分線、過濾、標註（簽證／合作衝突／已投過）、跨平台合併。"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from urllib.parse import urlsplit, urlunsplit

from .models import Job

COMPANY_SUFFIX = re.compile(
    r"(股份有限公司|有限公司|台灣分公司|分公司|公司|集團|"
    r"\b(inc|ltd|llc|co|corp|corporation|limited|pte|plc|gmbh|taiwan|branch|"
    r"global|group|holdings?|international|technolog(?:y|ies)|labs?)\b\.?)",
    re.I,
)
NON_WORD = re.compile(r"[\W_]+", re.U)
SOURCE_PRIORITY = {"ats": 0, "104": 1, "cake": 2, "linkedin": 3, "indeed": 4}
TAIWAN_RE = re.compile(r"taiwan|taipei|hsinchu|taichung|kaohsiung|台灣|臺灣|台北|臺北|新北|新竹|台中|臺中|高雄|桃園", re.I)

VISA_NEG = re.compile(
    r"(?:no|not|unable to|cannot|can't|won't|will not|do not|does not|don't)\s+"
    r"(?:be\s+)?(?:able to\s+)?(?:provide\s+|offer\s+)?(?:visa\s+|work\s+permit\s+)?sponsor\w*"
    r"|without\s+(?:visa\s+)?sponsorship"
    r"|must\s+(?:already\s+)?(?:have|hold|possess)\s+(?:the\s+|a\s+valid\s+)?(?:right|authori[sz]ation|eligibility)\s+to\s+work"
    r"|(?:citizens?|permanent residents?)\s+only|ビザサポート(?:は)?(?:なし|ありません)",
    re.I,
)
VISA_POS = re.compile(
    r"visa\s+sponsorship|sponsor\w*\s+(?:a\s+|your\s+|the\s+)?(?:work\s+)?(?:visa|employment pass|work permit)"
    r"|will\s+sponsor|relocation\s+(?:support|assistance|package|allowance)|visa\s+support"
    r"|employment\s+pass|work\s+permit\s+(?:support|sponsorship|assistance)|ビザ(?:サポート|支援|取得支援)|就労ビザ",
    re.I,
)


# ---------- 正規化 ----------
def norm_company(s: str) -> str:
    s = re.sub(r"[（(].*?[)）]", "", s or "")
    return NON_WORD.sub("", COMPANY_SUFFIX.sub("", s.lower()))


def norm_title(s: str) -> str:
    s = re.sub(r"[（(\[【].*?[)）\]】]", "", s or "")
    return NON_WORD.sub("", s.lower())


def norm_url(u: str) -> str:
    try:
        p = urlsplit((u or "").strip())
    except ValueError:
        return (u or "").strip()
    path = p.path.rstrip("/")
    m = re.search(r"/jobs/view/(?:[^/]*-)?(\d{6,})", path)  # LinkedIn 網址統一成 job id
    if m and "linkedin." in p.netloc:
        return f"linkedin:{m.group(1)}"
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def merge_key(j: Job) -> str:
    if not j.company:
        return ""
    return f"m:{norm_company(j.company)}|{norm_title(j.title)}"


# ---------- 分線 ----------
def classify(j: Job) -> None:
    """來源沒指定分線時（Job Alert 信、官方職缺頁），依地點判斷。"""
    if j.line:
        return
    j.line = "backup" if TAIWAN_RE.search(j.location or "") and j.remote != "full" else "main"


# ---------- 過濾 ----------
def _word_hit(words: list[str], text: str) -> bool:
    t = text.lower()
    for w in words:
        w = w.lower().strip()
        if not w:
            continue
        if re.fullmatch(r"[a-z0-9 .\-]+", w):
            if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", t):
                return True
        elif w in t:
            return True
    return False


def passes(j: Job, s: dict, today: date | None = None) -> tuple[bool, str]:
    """回傳 (是否保留, 排除原因)。"""
    if _word_hit(s["exclude"], f"{j.title} {j.company}"):
        return False, "排除字"
    line = s["main"] if j.line == "main" else s["backup"]
    if j.line == "backup" and not _word_hit(s["backup"]["levels"], j.title):
        return False, "職級"
    floor = line.get("salary_min_year_twd") or 0
    if floor:
        if j.has_salary:
            top = j.month_twd_max or j.month_twd_min
            if top * 12 < floor:
                return False, "薪資"
        elif not s.get("include_unknown_salary", True):
            return False, "薪資未提供"
    if j.posted and s.get("max_age_days") and j.source != "ats":  # 官方職缺頁只要還開著就算
        today = today or date.today()
        if j.posted < today - timedelta(days=s["max_age_days"]):
            return False, "過舊"
    return True, ""


# ---------- 標註 ----------
def _snippet(text: str, m: re.Match, width: int = 70) -> str:
    a, b = max(0, m.start() - width // 2), min(len(text), m.end() + width // 2)
    return " ".join(text[a:b].split())


def tag(j: Job, s: dict, applied: dict[str, str]) -> None:
    """applied：{正規化網址或合併 key: 投遞日期}"""
    if j.line == "main" and j.description:
        m = VISA_NEG.search(j.description)
        if m:
            j.visa = "-" + _snippet(j.description, m)
        else:
            m = VISA_POS.search(j.description)
            if m:
                j.visa = "+" + _snippet(j.description, m)
    j.conflicts = [c for c in s["conflicts"] if _word_hit([c], j.company)]
    it = s.get("interests") or {}
    j.interest = [c for c in it.get("companies", []) if _word_hit([c], j.company)] + \
                 [t for t in it.get("topics", []) if _word_hit([t], f"{j.title}\n{j.description}")]
    for key in (norm_url(j.url), merge_key(j)):
        if key and key in applied:
            j.applied = applied[key]
            break


def applied_index(rows) -> dict[str, str]:
    idx = {}
    for url, mkey, _note, ts in rows:
        d = datetime.fromtimestamp(ts).strftime("%m/%d")
        idx[norm_url(url)] = d
        if mkey:
            idx[mkey] = d
    return idx


# ---------- 合併 ----------
def _similar(a: Job, b: Job) -> bool:
    ca, cb = norm_company(a.company), norm_company(b.company)
    if not ca or not cb:
        return False
    short, long_ = sorted((ca, cb), key=len)
    same_co = ca == cb or (len(short) >= 5 and long_.startswith(short)) \
        or SequenceMatcher(None, ca, cb).ratio() >= 0.85  # Bullish ↔ Bullish Global
    if not same_co:
        return False
    return SequenceMatcher(None, norm_title(a.title), norm_title(b.title)).ratio() >= 0.85


def merge(jobs: list[Job]) -> list[Job]:
    """跨平台合併同一職缺：官方頁與有薪資者優先，其他來源連結放到 also。"""
    jobs = sorted(jobs, key=lambda j: (not j.has_salary, SOURCE_PRIORITY.get(j.source, 9)))
    out: list[Job] = []
    for j in jobs:
        for kept in out:
            same_source_dup = (kept.source == j.source and merge_key(j)
                               and merge_key(kept) == merge_key(j))  # 同一職位開在多個地點
            if same_source_dup or (kept.source != j.source and _similar(kept, j)):
                if same_source_dup:
                    if j.location and j.location not in kept.location:
                        kept.location = f"{kept.location} / {j.location}".strip(" /")
                elif all(src != j.source for src, _ in kept.also):
                    kept.also.append((j.source, j.url))
                kept.dup_keys += [j.uid, merge_key(j)]
                if j.score is not None and (kept.score is None or j.score > kept.score):
                    kept.score, kept.reason, kept.basis = j.score, j.reason, j.basis
                if not kept.description and j.description:  # 例：LinkedIn 沒內文，借 Indeed 的
                    kept.description = j.description
                kept.visa = kept.visa or j.visa
                kept.interest = kept.interest or j.interest
                kept.applied = kept.applied or j.applied
                break
        else:
            out.append(j)
    return out
