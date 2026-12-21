"""爬取＋評分＋推送。由 bot 依排程啟動為子程序，也可手動執行。

    python -m jobbot.run                         # 每日摘要（104/Cake/Indeed/LinkedIn/Job Alert 信）
    python -m jobbot.run --mode ats              # 檢查官方職缺頁，有新職缺或下架就即時通知
    python -m jobbot.run --dry-run               # 只印出結果，不推送、不記錄
    python -m jobbot.run --source 104 --dry-run  # 只測單一來源
    python -m jobbot.run --force                 # 忽略 LinkedIn 的 20 小時間隔
"""
from __future__ import annotations

import argparse
import fcntl
import logging
import sys
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import config, db, pending, process, salary, scoring, summary, telegram
from .models import Job
from .sources import SOURCES, ats, linkedin_detail, linkedin_email

log = logging.getLogger("jobbot.run")


def collect(settings: dict, conn, only: str | None, force: bool, dry: bool):
    all_jobs, errors, skipped = {}, {}, []
    last_runs = db.kv_get(conn, "last_source_run", {}) or {}
    for src, fn in SOURCES.items():
        if only and src != only:
            continue
        if not only and not settings["sources"].get(src, True):
            continue
        min_h = config.SOURCE_MIN_INTERVAL_HOURS.get(src, 0)
        if min_h and not force and not dry and time.time() - last_runs.get(src, 0) < min_h * 3600:
            skipped.append(src)
            continue
        try:
            if src == "linkedin_email":
                jobs, partial = linkedin_email.collect(settings, conn, dry)
            else:
                jobs, partial = fn(settings)
        except Exception as e:  # noqa: BLE001
            log.exception("%s 失敗", src)
            jobs, partial = [], [f"{type(e).__name__}: {e}"]
        for j in jobs:
            all_jobs.setdefault(j.uid, j)
        log.info("%s：取得 %d 筆，錯誤 %d", src, len(jobs), len(partial))
        if partial:
            errors[src] = "；".join(partial)
        if jobs and not dry:
            last_runs[src] = time.time()
    if not dry:
        db.kv_set(conn, "last_source_run", last_runs)
    return list(all_jobs.values()), errors, skipped


def pipeline(raw: list[Job], settings: dict, conn, today: date, dry: bool, queued: frozenset = frozenset()):
    """過濾 → 補內文 → 標註 → 評分 → 合併。回傳 (保留的職缺, 低分職缺, 沒評到分的職缺, 統計)。

    queued：從待補佇列拿回來的職缺 uid。它們第一次抓到時已檢查過刊登天數，
    這裡不再套用，否則在佇列裡等久了會被當成太舊而靜默濾掉。
    """
    stats = {"raw": len(raw)}
    rates = salary.get_rates(conn)
    if not dry:
        raw = [j for j in raw if not db.is_seen(conn, [j.uid])]

    # Job Alert 信只有 job id，先補齊職稱／公司／地點
    budget = config.LINKEDIN_DETAIL_MAX
    first = [j for j in raw if j.source == "linkedin" and not j.company]
    ok, derr = linkedin_detail.enrich(first, budget)
    budget -= len(first[:budget])

    no_age = {**settings, "max_age_days": 0}
    passed, rejected = [], set()
    for j in raw:
        if not j.title:
            continue
        salary.normalize(j, rates)
        process.classify(j)
        keep, _why = process.passes(j, no_age if j.uid in queued else settings, today)
        if not keep:
            rejected.add(j.uid)
        # 佇列裡的職缺不做 merge_key 去重：同公司同職稱的另一筆被標已讀，不代表這筆已經有結果
        elif j.uid in queued or dry or not db.is_seen(conn, [process.merge_key(j)]):
            passed.append(j)
    stats["rejected"] = rejected
    stats["passed"] = len(passed)

    # 先跨平台合併：同一職缺只評一次，LinkedIn 沒內文時可借用 Indeed 等來源的內文
    passed = process.merge(passed)
    applied = process.applied_index(db.list_applied(conn))
    for j in passed:
        process.tag(j, settings, applied)
    _n, err1 = scoring.score_jobs(passed, conn)
    floor = settings["score_min"]

    # LinkedIn 只有標題的：分數接近或高於門檻的優先打開職缺頁補內文，再重評
    cand = [j for j in passed if j.source == "linkedin" and not j.description
            and (j.score is None or j.score >= floor - config.PENDING_MARGIN)]
    cand.sort(key=lambda j: -(j.score if j.score is not None else 10))
    _ok2, derr2 = linkedin_detail.enrich(cand, budget)
    stats["detail_err"] = derr2 or derr
    got = [j for j in cand if j.description]
    for j in got:
        process.tag(j, settings, applied)
    _n, err2 = scoring.score_jobs(got, conn)
    stats["score_err"] = err1 or err2

    if scoring.enabled():
        # 有評分時，這次沒評到的（超過單次上限或 API 錯誤）不推也不標已讀，由日報放進待補佇列下次重評
        kept = [j for j in passed if j.score is not None and j.score >= floor]
        unscored = [j for j in passed if j.score is None]
    else:
        kept, unscored = passed, []
    low = [j for j in passed if j.score is not None and j.score < floor]
    stats["kept"] = len(kept)
    log.info("原始 %d → 條件 %d → 評分後 %d（沒評到 %d）", stats["raw"], stats["passed"], stats["kept"], len(unscored))
    return kept, low, unscored, stats


def _keys(jobs: list[Job]) -> list[str]:
    return [k for j in jobs for k in (j.uid, process.merge_key(j), *j.dup_keys)]


def run_daily(args, settings, conn, today) -> int:
    if not (settings["main"]["keywords"] or settings["backup"]["keywords"]):
        msg = "還沒有設定關鍵字，請先用 /kw main add 或 /kw backup add"
        print(msg) if args.dry_run else telegram.send(msg)
        return 0
    raw, errors, skipped = collect(settings, conn, args.source, args.force, args.dry_run)
    ats_err = db.kv_get(conn, "ats_errors") or []
    if ats_err and not args.source:
        errors["ats"] = "；".join(ats_err)
    use_pending = args.source is None  # 只跑單一來源時不動佇列，以免把其他來源的待評職缺判成過期
    queued = frozenset()
    if use_pending:  # 上次待補內文或沒評到分的職缺再評一次（官網檢查時可能已補到內文）
        by_uid = {j.uid: j for j in raw}
        waiting_jobs = pending.jobs(conn)
        for j in waiting_jobs:
            if j.uid not in by_uid or j.description:
                by_uid[j.uid] = j
        raw = list(by_uid.values())
        queued = frozenset(j.uid for j in waiting_jobs)
    kept, low, unscored, stats = pipeline(raw, settings, conn, today, args.dry_run, queued)
    expired = []
    if use_pending and not args.dry_run:
        # 保險：佇列裡的職缺這次若沒有任何結果（沒推送、沒判低分、沒進待補、也不是被條件濾掉），原樣留在佇列
        done = {k for j in kept + low + unscored for k in (j.uid, *j.dup_keys)} | stats["rejected"]
        carry = [j for j in waiting_jobs if j.uid not in done and not db.is_seen(conn, [j.uid])]
        for j in carry:  # 佇列裡存的職缺不含分數，從評分快取補回（到期列出時才有分數可看）
            j.score, j.reason, j.basis = db.get_score(conn, j.uid) or (j.score, j.reason, j.basis)
        waiting, low, expired = pending.update(conn, low, settings["score_min"], unscored, carry)
        stats["pending"] = len(waiting)
    else:
        stats["pending"] = sum(pending.is_pending(j, settings["score_min"]) for j in low) + len(unscored)
    msgs = summary.build(kept, settings, errors, skipped, stats, today, expired)
    if args.dry_run:
        for m in msgs:
            print(m, "\n" + "=" * 40)
        return 0
    for m in msgs:
        telegram.send(m, reply_markup=m.kb) if m.kb else telegram.send(m)
    shown = sorted(kept, key=lambda j: -(j.score or 5))[: settings.get("max_items", 40)]
    db.mark_seen(conn, _keys(shown) + _keys(low))
    db.add_history(conn, shown + expired)
    gone = {j.uid for j in expired}
    db.add_low(conn, [j for j in low if j.uid not in gone])
    db.prune_seen(conn)
    db.kv_set(conn, "last_run", {"date": today.isoformat(), "ts": time.time(), "count": len(kept)})
    return 0


def run_ats(args, settings, conn, today) -> int:
    if not settings["watch"]:
        print("沒有監看中的官方職缺頁") if args.dry_run else None
        return 0
    new, errors, closed = ats.check(settings, conn, args.dry_run, include_first=scoring.enabled() or args.dry_run)
    kept, low, _unscored, _stats = pipeline(new, settings, conn, today, args.dry_run)
    kept = kept[: settings.get("max_items", 40)]
    msgs = summary.build_ats(kept, closed, errors, settings)
    if args.dry_run:
        for m in msgs or ["（沒有新職缺或下架）"]:
            print(m, "\n" + "=" * 40)
        if errors:
            print("錯誤：", errors)
        return 0
    db.kv_set(conn, "ats_errors", errors)
    for m in msgs:
        telegram.send(m, reply_markup=m.kb) if m.kb else telegram.send(m)
    db.mark_seen(conn, _keys(kept) + _keys(low))
    db.add_history(conn, kept)
    db.add_low(conn, low)
    ats.mark_notified(conn, [j.uid for j in kept])
    db.kv_set(conn, "last_ats_run", time.time())
    n, err = pending.fill(conn)  # 與 LinkedIn 搜尋錯開時段，順便補待評職缺的內文
    if n or err:
        log.info("LinkedIn 待補內文：補到 %d 筆 %s", n, err)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["daily", "ats"], default="daily")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--source", choices=list(SOURCES))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock = open(config.DB_PATH.parent / "run.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.warning("已有一個爬取程序在執行，略過")
        return 1

    conn = db.connect()
    settings = db.load_settings(conn)
    today = datetime.now(ZoneInfo(config.TZ_NAME)).date()
    if args.mode == "ats":
        return run_ats(args, settings, conn, today)
    return run_daily(args, settings, conn, today)


if __name__ == "__main__":
    sys.exit(main())
