"""LinkedIn 待補內文佇列。

LinkedIn 搜尋完立刻去開職缺頁，常被 429 擋住。僅依標題評分、分數接近門檻的職缺
先不判定為低分，存在這裡；之後每次官網檢查（與 LinkedIn 搜尋錯開時段）順便補幾筆內文，
下一次日報再用內文重評。評分失敗（API 錯誤、超過單次上限）的職缺也放這裡，下次重評。
超過 PENDING_DAYS 天仍沒結果（或佇列滿了）的不靜默丟掉：回傳給日報列在「👀 只有標題、可能相關」。
"""
from __future__ import annotations

import dataclasses
import time
from datetime import date

from . import config, db
from .models import Job
from .sources import linkedin_detail

KEY = "li_pending"
_FIELDS = {f.name for f in dataclasses.fields(Job)}


def _dump(j: Job) -> dict:
    d = dataclasses.asdict(j)
    d["posted"] = j.posted.isoformat() if j.posted else None
    for k in ("score", "reason", "basis", "visa", "conflicts", "interest", "applied", "also", "dup_keys"):
        d.pop(k, None)
    return d


def _load(d: dict) -> Job:
    d = {k: v for k, v in d.items() if k in _FIELDS}
    if d.get("posted"):
        d["posted"] = date.fromisoformat(d["posted"])
    return Job(**d)


def load(conn) -> dict:
    """{uid: {"ts": 首次加入時間, "job": dict}}"""
    return db.kv_get(conn, KEY, {}) or {}


def jobs(conn) -> list[Job]:
    return [_load(e["job"]) for e in load(conn).values()]


def is_pending(j: Job, floor: float) -> bool:
    return (j.source == "linkedin" and not j.description and j.score is not None
            and floor - config.PENDING_MARGIN <= j.score < floor)


def update(conn, low: list[Job], floor: float, unscored: list[Job] = (),
           carry: list[Job] = ()) -> tuple[list[Job], list[Job], list[Job]]:
    """用這次的低分與沒評到分的職缺重建佇列。

    carry：原本就在佇列、這次卻沒有任何結果的職缺，原樣保留（加入時間不變），到期一樣列出。

    回傳 (放進佇列的, 要標成已讀的, 等太久或佇列滿了、改請使用者自己確認的)。
    第三組也包含在第二組裡（列出後就標成已讀，不會重複出現）。
    """
    old, now = load(conn), time.time()
    new, keep_low, expired = {}, [], []
    # 沒評到分的先排（要重評），其次是接近門檻的、分數高的在前（補內文時先補）
    cands = list(unscored) + list(carry) + sorted((j for j in low if is_pending(j, floor)), key=lambda j: -(j.score or 0))
    for j in cands:
        ts = old.get(j.uid, {}).get("ts", now)
        if now - ts < config.PENDING_DAYS * 86400 and len(new) < config.PENDING_MAX:
            new[j.uid] = {"ts": ts, "job": _dump(j)}
        else:
            expired.append(j)
            keep_low.append(j)
    keep_low += [j for j in low if not is_pending(j, floor)]
    db.kv_set(conn, KEY, new)
    return [_load(e["job"]) for e in new.values()], keep_low, expired


def fill(conn, limit: int = config.PENDING_FILL_PER_ATS) -> tuple[int, str]:
    """補佇列中還沒有內文的職缺（分數高的先）。"""
    data = load(conn)
    todo = [(uid, _load(e["job"])) for uid, e in data.items() if not e["job"].get("description")]
    if not todo:
        return 0, ""
    ok, err = linkedin_detail.enrich([j for _, j in todo], limit)
    for uid, j in todo:
        if j.description:
            data[uid]["job"]["description"] = j.description
    db.kv_set(conn, KEY, data)
    return ok, err
