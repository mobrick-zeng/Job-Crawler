"""統計與 CSV 匯出（/stats、/export）。"""
from __future__ import annotations

import csv
import io
import time
from collections import Counter
from datetime import datetime

from . import db
from .sources import LABELS
from .telegram import esc

MARK_NAMES = {"applied": "✅ 已投", "skip": "🙈 不要", "interest": "💡 關注", "exclude": "🚫 排除"}
BAR_MAX = 12


def _bar(n: int, top: int) -> str:
    return "▇" * max(1, round(n / top * BAR_MAX)) if n and top else ""


def stats_text(conn, days: int, tz) -> str:
    since = int(time.time()) - days * 86400
    hist = conn.execute("SELECT ts, line, source, company, score, status FROM history WHERE ts>=?", (since,)).fetchall()
    low = conn.execute("SELECT score FROM low_jobs WHERE ts>=?", (since,)).fetchall()
    lines = [f"<b>📊 統計（近 {days} 天）</b>"]

    n_main = sum(r[1] == "main" for r in hist)
    lines.append(f"推送 {len(hist)} 筆（主線 {n_main}、備案線 {len(hist) - n_main}）· 低分沒推 {len(low)} 筆")
    if hist:
        src = Counter(r[2] for r in hist)
        lines.append("來源：" + " · ".join(f"{LABELS.get(k, k)} {v}" for k, v in src.most_common()))
        scores = [r[4] for r in hist if r[4] is not None]
        bands = [("9+", 9, 99), ("8–9", 8, 9), ("7–8", 7, 8), ("7 以下", -1, 7)]
        dist = [(name, sum(lo <= s < hi for s in scores)) for name, lo, hi in bands]
        lines.append("分數：" + " · ".join(f"{name} {n}" for name, n in dist if n)
                     + (f" · 未評分 {len(hist) - len(scores)}" if len(hist) > len(scores) else ""))
        marks = Counter(r[5] for r in hist if r[5])
        if marks:
            lines.append("按鈕標記：" + " · ".join(f"{MARK_NAMES[k]} {marks[k]}" for k in MARK_NAMES if marks[k]))
        top = Counter(r[3] for r in hist if r[3]).most_common(5)
        if top:
            lines.append("推送最多的公司：" + "、".join(f"{esc(c)}（{n}）" for c, n in top))

        weeks = Counter()
        for r in hist:
            d = datetime.fromtimestamp(r[0], tz).date()
            weeks[d.toordinal() - d.weekday()] += 1  # 以週一為一週的開始
        if len(weeks) > 1:
            peak = max(weeks.values())
            lines.append("\n<b>每週推送</b>")
            for k in sorted(weeks)[-12:]:
                d = datetime.fromordinal(k)
                lines.append(f"<code>{d:%m/%d} {weeks[k]:>3}</code> {_bar(weeks[k], peak)}")

    prog = Counter(r[4] for r in db.list_progress(conn, active_only=False))
    total = sum(prog.values())
    if total:
        lines.append("\n<b>投遞（全部）</b>")
        lines.append(f"📨 已投遞 {prog['applied']} · 🗣️ 面試中 {prog['interview']} · 🎉 Offer {prog['offer']} · "
                     f"❌ 未錄取 {prog['rejected']} · 🚪 放棄 {prog['withdrawn']}")
        reached = prog["interview"] + prog["offer"]
        lines.append(f"共 {total} 筆，目前在面試或拿到 Offer 的比例 {reached / total:.0%}")
    return "\n".join(lines)


EXPORTS = {
    "history": ("推送紀錄",
                "SELECT ts, line, source, title, company, location, url, score, reason, status, description "
                "FROM history ORDER BY ts DESC",
                ["推送時間", "線", "來源", "職稱", "公司", "地點", "網址", "分數", "評分理由", "標記", "內文"]),
    "low": ("低分沒推送",
            "SELECT ts, line, source, title, company, location, url, score, reason FROM low_jobs ORDER BY ts DESC",
            ["時間", "線", "來源", "職稱", "公司", "地點", "網址", "分數", "評分理由"]),
    "applied": ("投遞進度",
                "SELECT ts, note, url, COALESCE(status, 'applied'), COALESCE(updated, ts), memo "
                "FROM applied ORDER BY ts DESC",
                ["投遞時間", "名稱", "網址", "狀態", "最後更新", "備註"]),
}
STATUS_NAMES = {"applied": "已投遞", "interview": "面試中", "offer": "Offer", "rejected": "未錄取",
                "withdrawn": "放棄", "skip": "不要", "interest": "關注", "exclude": "排除"}
TS_COLS = {"推送時間", "時間", "投遞時間", "最後更新"}


def export_csv(conn, kind: str, tz) -> tuple[str, bytes, int]:
    """回傳 (檔名, CSV 內容, 筆數)。用 UTF-8 BOM，Excel 直接開不會亂碼。"""
    name, sql, header = EXPORTS[kind]
    rows = conn.execute(sql).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        out = []
        for col, v in zip(header, r):
            if col in TS_COLS and v is not None:
                v = datetime.fromtimestamp(v, tz).strftime("%Y-%m-%d %H:%M")
            elif col == "線":
                v = {"main": "主線", "backup": "備案線"}.get(v, v)
            elif col == "來源":
                v = LABELS.get(v, v)
            elif col in ("狀態", "標記"):
                v = STATUS_NAMES.get(v, v)
            out.append("" if v is None else v)
        w.writerow(out)
    day = datetime.now(tz).strftime("%Y%m%d")
    return f"{kind}-{day}.csv", buf.getvalue().encode("utf-8-sig"), len(rows)
