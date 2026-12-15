"""組合推送訊息：每日摘要、官方職缺頁即時通知。"""
from __future__ import annotations

from datetime import date

from . import config, salary
from .models import LINE_LABELS, REMOTE_LABELS, Job
from .sources import LABELS
from .telegram import esc, split_blocks


def _link_label(source: str, url: str) -> str:
    if source == "ats":
        return "官網"
    return LABELS.get(source, source)


def job_block(j: Job) -> str:
    links = [f'<a href="{esc(j.url)}">{_link_label(j.source, j.url)}</a>']
    links += [f'<a href="{esc(u)}">{_link_label(s, u)}</a>' for s, u in j.also]

    head = f"<b>{esc(j.title)}</b>"
    if j.score is not None:
        head += f"　⭐{j.score:.1f}"
    elif not j.basis:
        head += "　（未評分）"

    where = [x for x in (j.location[:40], REMOTE_LABELS.get(j.remote, "")) if x]
    lines = [head, f"🏢 {esc(j.company)}" + (f" · 📍 {esc(' · '.join(where))}" if where else "")]
    lines.append(f"💰 {esc(salary.describe(j))}")
    if j.reason:
        lines.append(f"💬 {esc(j.reason)}")
    if j.visa.startswith("+"):
        lines.append(f"🛂 <i>{esc(j.visa[1:])}</i>")
    elif j.visa.startswith("-"):
        lines.append(f"⛔ 簽證：<i>{esc(j.visa[1:])}</i>")
    if j.interest:
        lines.append(f"💡 關注：{esc('、'.join(dict.fromkeys(j.interest)))}")
    if j.conflicts:
        lines.append(f"⚠️ 合作／競品衝突：{esc('、'.join(j.conflicts))}")
    if j.applied:
        lines.append(f"📮 {j.applied} 已投過，請直接聯絡招募，不要重投")
    lines.append(f"🔗 {' | '.join(links)}")
    return "\n".join(lines)


def _sorted(jobs: list[Job]) -> list[Job]:
    return sorted(jobs, key=lambda j: (
        -(j.score if j.score is not None else 5.0),
        -(j.posted.toordinal() if j.posted else 0),
    ))


def _sections(jobs: list[Job], labels: dict | None = None) -> list[str]:
    labels = {**LINE_LABELS, **(labels or {})}
    blocks = []
    for line in ("main", "backup"):
        items = _sorted([j for j in jobs if j.line == line])
        if items:
            blocks.append(f"━━ {esc(labels[line])}（{len(items)}）━━")
            blocks.extend(job_block(j) for j in items)
    return blocks


EXPIRED_SHOW = 30


def expired_block(jobs: list[Job]) -> str:
    """待補佇列裡等太久仍沒補到內文（或沒評到分）的職缺：列出連結，請使用者自己點開確認。"""
    lines = [f"👀 <b>只有標題、可能相關</b>（{len(jobs)}）— 一直補不到內文或評不到分，請自行點開確認"]
    for j in jobs[:EXPIRED_SHOW]:
        score = f"⭐{j.score:.1f}（僅依標題）" if j.score is not None else "未評分"
        who = f"｜{esc(j.company)}" if j.company else ""
        lines.append(f'• <a href="{esc(j.url)}">{esc(j.title)}</a>{who}｜{score}')
    if len(jobs) > EXPIRED_SHOW:
        lines.append(f"…另 {len(jobs) - EXPIRED_SHOW} 筆未列出")
    return "\n".join(lines)


def build(jobs: list[Job], settings: dict, errors: dict[str, str], skipped: list[str],
          stats: dict | None = None, today: date | None = None, expired: list[Job] | None = None) -> list[str]:
    today = today or date.today()
    max_items = settings.get("max_items", 40)
    shown = _sorted(jobs)[:max_items]

    head = f"📋 <b>職缺日報 {today:%m/%d}</b>　共 {len(jobs)} 筆"
    if len(jobs) > max_items:
        head += f"（顯示前 {max_items} 筆，其餘明天）"
    blocks = [head] + _sections(shown, settings.get("labels"))
    if not jobs:
        blocks.append("今天沒有符合條件的新職缺。")
    if expired:
        blocks.append(expired_block(expired))

    foot = []
    if stats:
        foot.append(
            f"📊 抓到 {stats.get('raw', 0)} 筆 → 條件過濾後 {stats.get('passed', 0)} 筆 → "
            f"評分 {settings['score_min']:g} 分以上 {stats.get('kept', 0)} 筆"
        )
        if stats.get("pending"):
            foot.append(f"⏳ {stats['pending']} 筆職缺等補內文或重新評分（LinkedIn 只有標題、分數接近門檻，或這次沒評到分）")
        if stats.get("score_err"):
            foot.append(f"⚠️ 評分：{esc(stats['score_err'])}")
        if stats.get("detail_err"):
            foot.append(f"⚠️ LinkedIn 內文：{esc(stats['detail_err'])}")
    for src, msg in errors.items():
        foot.append(f"⚠️ {LABELS.get(src, src)}：{esc(msg[:300])}")
    for src in skipped:
        hrs = config.SOURCE_MIN_INTERVAL_HOURS.get(src, 0)
        foot.append(f"⏭ {LABELS.get(src, src)}：距上次抓取未滿 {hrs} 小時，略過（/now force 可強制）")
    if foot:
        blocks.append("\n".join(foot))
    return split_blocks(blocks)


def build_ats(jobs: list[Job], closed: list[tuple], errors: list[str], settings: dict | None = None) -> list[str]:
    blocks = []
    if jobs:
        blocks.append(f"🆕 <b>官方職缺頁新職缺</b>（{len(jobs)}）")
        blocks += _sections(jobs, (settings or {}).get("labels"))
    if closed:
        lines = [f"🚫 <b>已下架</b>（{len(closed)}）"]
        lines += [f'• {esc(c)}：<a href="{esc(u)}">{esc(t)}</a>' for c, t, u in closed]
        blocks.append("\n".join(lines))
    if errors and blocks:
        blocks.append("⚠️ " + "\n⚠️ ".join(esc(e) for e in errors))
    return split_blocks(blocks) if blocks else []
