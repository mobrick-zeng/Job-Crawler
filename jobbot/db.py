"""SQLite：設定、已通知職缺、評分快取、官方職缺頁追蹤、已投遞紀錄。"""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import time
from datetime import datetime
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scores (
    uid TEXT PRIMARY KEY, score REAL, reason TEXT, basis TEXT, ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ats_jobs (
    uid TEXT PRIMARY KEY, board TEXT NOT NULL, company TEXT, title TEXT, url TEXT,
    first_seen INTEGER, last_seen INTEGER, notified INTEGER DEFAULT 0, closed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS applied (
    url TEXT PRIMARY KEY, mkey TEXT, note TEXT, ts INTEGER NOT NULL,
    status TEXT DEFAULT 'applied', updated INTEGER, memo TEXT
);
CREATE TABLE IF NOT EXISTS history (
    uid TEXT PRIMARY KEY, ts INTEGER NOT NULL, line TEXT, source TEXT,
    title TEXT, company TEXT, location TEXT, url TEXT, score REAL, reason TEXT
);
CREATE INDEX IF NOT EXISTS history_ts ON history(ts);
CREATE TABLE IF NOT EXISTS low_jobs (
    uid TEXT PRIMARY KEY, ts INTEGER NOT NULL, line TEXT, source TEXT,
    title TEXT, company TEXT, location TEXT, url TEXT, score REAL, reason TEXT
);
CREATE INDEX IF NOT EXISTS low_jobs_ts ON low_jobs(ts);
"""
HISTORY_DAYS = 365
HISTORY_DESC_MAX = 20000  # 推送紀錄裡每筆內文最多存幾字


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(history)")}
    for col in ("description", "jid", "status"):  # 舊資料庫：推送紀錄補上新欄位
        if col not in cols:
            conn.execute(f"ALTER TABLE history ADD COLUMN {col} TEXT")
    if "jid" not in cols:
        rows = conn.execute("SELECT uid FROM history").fetchall()
        conn.executemany("UPDATE history SET jid=? WHERE uid=?", [(job_id(u), u) for (u,) in rows])
    conn.execute("CREATE INDEX IF NOT EXISTS history_jid ON history(jid)")
    acols = {r[1] for r in conn.execute("PRAGMA table_info(applied)")}
    if "status" not in acols:  # 舊資料庫：已投遞補上進度欄位
        conn.execute("ALTER TABLE applied ADD COLUMN status TEXT DEFAULT 'applied'")
        conn.execute("ALTER TABLE applied ADD COLUMN updated INTEGER")
        conn.execute("ALTER TABLE applied ADD COLUMN memo TEXT")
        conn.execute("UPDATE applied SET status='applied', updated=ts")
    conn.commit()
    return conn


def job_id(uid: str) -> str:
    """職缺的短代號（Telegram 按鈕資料上限 64 bytes，放不下完整 uid）。"""
    return hashlib.sha1(uid.encode()).hexdigest()[:10]


def kv_get(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
        (key, json.dumps(value, ensure_ascii=False)),
    )
    conn.commit()


def _deep_merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def load_settings(conn: sqlite3.Connection) -> dict:
    s = copy.deepcopy(config.DEFAULT_SETTINGS)
    stored = kv_get(conn, "settings")
    if stored is None and config.SEED_PATH.exists():
        # 第一次啟動：套用 data/seed_settings.json
        stored = json.loads(config.SEED_PATH.read_text(encoding="utf-8"))
        _deep_merge(s, stored)
        save_settings(conn, s)
        return s
    return _deep_merge(s, stored or {})


def save_settings(conn: sqlite3.Connection, settings: dict) -> None:
    kv_set(conn, "settings", settings)


# ---------- 已通知 ----------
def is_seen(conn: sqlite3.Connection, keys: Iterable[str]) -> bool:
    keys = [k for k in keys if k]
    if not keys:
        return False
    q = "SELECT 1 FROM seen WHERE key IN (%s) LIMIT 1" % ",".join("?" * len(keys))
    return conn.execute(q, keys).fetchone() is not None


def mark_seen(conn: sqlite3.Connection, keys: Iterable[str]) -> None:
    now = int(time.time())
    conn.executemany("INSERT OR IGNORE INTO seen(key, ts) VALUES(?, ?)", [(k, now) for k in keys if k])
    conn.commit()


def prune_seen(conn: sqlite3.Connection, days: int = 120) -> None:
    """刪除超過 days 天的已通知與評分紀錄。

    官方職缺頁上還開著的職缺每次檢查都會 touch()，所以要等下架後才開始倒數。
    """
    cutoff = int(time.time()) - days * 86400
    conn.execute("DELETE FROM seen WHERE ts < ?", (cutoff,))
    conn.execute("DELETE FROM scores WHERE ts < ?", (cutoff,))
    conn.execute("DELETE FROM history WHERE ts < ?", (int(time.time()) - HISTORY_DAYS * 86400,))
    conn.execute("DELETE FROM low_jobs WHERE ts < ?", (int(time.time()) - HISTORY_DAYS * 86400,))
    conn.commit()


def touch(conn: sqlite3.Connection, seen_keys: Iterable[str], score_uids: Iterable[str]) -> None:
    """把仍然開著的職缺的已通知與評分紀錄時間更新為現在，避免被 prune_seen 刪掉。"""
    now = int(time.time())
    conn.executemany("UPDATE seen SET ts=? WHERE key=?", [(now, k) for k in seen_keys if k])
    conn.executemany("UPDATE scores SET ts=? WHERE uid=?", [(now, u) for u in score_uids if u])
    conn.commit()


# ---------- 評分快取 ----------
def get_score(conn, uid: str):
    return conn.execute("SELECT score, reason, basis FROM scores WHERE uid=?", (uid,)).fetchone()


def put_score(conn, uid: str, score: float, reason: str, basis: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO scores(uid, score, reason, basis, ts) VALUES(?,?,?,?,?)",
        (uid, score, reason, basis, int(time.time())),
    )
    conn.commit()


# ---------- 已投遞 ----------
def add_applied(conn, url: str, mkey: str = "", note: str = "") -> None:
    """記錄已投遞；同一網址再記一次時只更新名稱，不動進度與備註。"""
    now = int(time.time())
    conn.execute(
        "INSERT INTO applied(url, mkey, note, ts, status, updated) VALUES(?,?,?,?, 'applied', ?) "
        "ON CONFLICT(url) DO UPDATE SET mkey=COALESCE(NULLIF(excluded.mkey, ''), mkey), "
        "note=COALESCE(NULLIF(excluded.note, ''), note)",
        (url, mkey, note, now, now),
    )
    conn.commit()


APPLIED_ACTIVE = ("applied", "interview", "offer")
MEMO_MAX = 1000


def list_progress(conn, active_only: bool = True) -> list[tuple]:
    """投遞進度：[(aid, url, note, ts, status, updated, memo)]，最近更新的在前。"""
    rows = conn.execute("SELECT url, note, ts, COALESCE(status, 'applied'), COALESCE(updated, ts), memo "
                        "FROM applied ORDER BY COALESCE(updated, ts) DESC").fetchall()
    return [(job_id(r[0]), *r) for r in rows if not active_only or r[3] in APPLIED_ACTIVE]


def applied_by_aid(conn, aid: str):
    for r in list_progress(conn, active_only=False):
        if r[0] == aid:
            return r
    return None


def set_progress(conn, url: str, status: str | None = None, memo_line: str | None = None) -> None:
    """更新投遞進度；memo_line 會加上日期接在備註後面（太長時捨棄最舊的）。"""
    now = int(time.time())
    if status:
        conn.execute("UPDATE applied SET status=?, updated=? WHERE url=?", (status, now, url))
    if memo_line:
        old = (conn.execute("SELECT memo FROM applied WHERE url=?", (url,)).fetchone() or [None])[0] or ""
        day = datetime.now(ZoneInfo(config.TZ_NAME)).strftime("%m/%d")
        memo = f"{old}\n{day} {memo_line}".strip()
        while len(memo) > MEMO_MAX and "\n" in memo:
            memo = memo.split("\n", 1)[1]
        conn.execute("UPDATE applied SET memo=?, updated=? WHERE url=?", (memo[-MEMO_MAX:], now, url))
    conn.commit()


def del_applied(conn, url: str) -> int:
    n = conn.execute("DELETE FROM applied WHERE url=?", (url,)).rowcount
    conn.execute("UPDATE history SET status=NULL WHERE url=? AND status='applied'", (url,))
    conn.commit()
    return n


def list_applied(conn) -> list[tuple]:
    return conn.execute("SELECT url, mkey, note, ts FROM applied ORDER BY ts DESC").fetchall()


def clear_scores(conn) -> int:
    n = conn.execute("DELETE FROM scores").rowcount
    conn.commit()
    return n


# ---------- 推送紀錄 ----------
def add_history(conn, jobs) -> None:
    now = int(time.time())
    # 再次推送同一職缺時更新內容，但保留按鈕標記的狀態（已投／不要…）
    conn.executemany(
        "INSERT INTO history(uid, ts, line, source, title, company, location, url, score, reason, description, jid) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET ts=excluded.ts, line=excluded.line, "
        "source=excluded.source, title=excluded.title, company=excluded.company, location=excluded.location, "
        "url=excluded.url, score=excluded.score, reason=excluded.reason, description=excluded.description, "
        "jid=excluded.jid",
        [(j.uid, now, j.line, j.source, j.title, j.company, j.location, j.url, j.score, j.reason,
          (j.description or "")[:HISTORY_DESC_MAX] or None, job_id(j.uid)) for j in jobs],
    )
    conn.commit()


def add_low(conn, jobs) -> None:
    """低於門檻、沒推送的職缺：留下職稱、公司等摘要（不含內文），方便事後查為什麼沒推。"""
    now = int(time.time())
    conn.executemany(
        "INSERT OR REPLACE INTO low_jobs(uid, ts, line, source, title, company, location, url, score, reason) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        [(j.uid, now, j.line, j.source, j.title, j.company, j.location, j.url, j.score, j.reason) for j in jobs],
    )
    conn.commit()


def history_job(conn, jid: str):
    """依短代號找推送過的職缺：(uid, title, company, url, status)"""
    return conn.execute("SELECT uid, title, company, url, status FROM history WHERE jid=?", (jid,)).fetchone()


def set_status(conn, jid: str, status: str | None) -> None:
    conn.execute("UPDATE history SET status=? WHERE jid=?", (status, jid))
    conn.commit()


def statuses(conn, jids: Iterable[str]) -> dict[str, str]:
    jids = list(jids)
    if not jids:
        return {}
    q = ",".join("?" * len(jids))
    return dict(conn.execute(f"SELECT jid, status FROM history WHERE jid IN ({q}) AND status IS NOT NULL", jids))


def _page(conn, table: str, cols: str, fields: tuple, query: str, offset: int, limit: int) -> tuple[int, list]:
    where, params = "", []
    if query:
        where = " WHERE " + " OR ".join(f"{f} LIKE ?" for f in fields)
        params = [f"%{query}%"] * len(fields)
    total = conn.execute(f"SELECT COUNT(*) FROM {table}{where}", params).fetchone()[0]
    rows = conn.execute(f"SELECT {cols} FROM {table}{where} ORDER BY ts DESC, score DESC LIMIT ? OFFSET ?",
                        [*params, limit, offset]).fetchall()
    return total, rows


def search_history(conn, query: str = "", offset: int = 0, limit: int = 20) -> tuple[int, list[tuple]]:
    """推送紀錄：搜尋職稱、公司、地點、內文。回傳 (總筆數, 這一頁)；
    每列 (ts, line, title, company, location, url, score, jid, status)"""
    return _page(conn, "history", "ts, line, title, company, location, url, score, jid, status",
                 ("title", "company", "location", "description"), query, offset, limit)


def top_history(conn, min_score: float, offset: int = 0, limit: int = 20) -> tuple[int, list[tuple]]:
    """推送紀錄中分數 ≥ min_score 的職缺，分數高到低（同分新的在前）。每列同 search_history"""
    total = conn.execute("SELECT COUNT(*) FROM history WHERE score >= ?", (min_score,)).fetchone()[0]
    rows = conn.execute("SELECT ts, line, title, company, location, url, score, jid, status FROM history "
                        "WHERE score >= ? ORDER BY score DESC, ts DESC LIMIT ? OFFSET ?",
                        (min_score, limit, offset)).fetchall()
    return total, rows


def search_low(conn, query: str = "", offset: int = 0, limit: int = 20) -> tuple[int, list[tuple]]:
    """低分沒推送的職缺：搜尋職稱、公司、地點、評分理由。
    每列 (ts, line, title, company, location, url, score, reason, uid)"""
    return _page(conn, "low_jobs", "ts, line, title, company, location, url, score, reason, uid",
                 ("title", "company", "location", "reason"), query, offset, limit)


LOW_COLS = "uid, ts, line, source, title, company, location, url, score, reason"


def low_by_lid(conn, lid: str):
    """依短代號找低分職缺：(uid, ts, line, source, title, company, location, url, score, reason)"""
    for (uid,) in conn.execute("SELECT uid FROM low_jobs"):
        if job_id(uid) == lid:
            return conn.execute(f"SELECT {LOW_COLS} FROM low_jobs WHERE uid=?", (uid,)).fetchone()
    return None


def del_low(conn, uid: str) -> None:
    conn.execute("DELETE FROM low_jobs WHERE uid=?", (uid,))
    conn.commit()


def update_low_score(conn, uid: str, score: float, reason: str) -> None:
    conn.execute("UPDATE low_jobs SET score=?, reason=? WHERE uid=?", (score, reason, uid))
    conn.commit()
