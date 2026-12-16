"""SQLite：設定、已通知職缺、評分快取、官方職缺頁追蹤、已投遞紀錄。"""
from __future__ import annotations

import copy
import json
import sqlite3
import time
from typing import Any, Iterable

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
    url TEXT PRIMARY KEY, mkey TEXT, note TEXT, ts INTEGER NOT NULL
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
    if "description" not in cols:  # 舊資料庫：推送紀錄補上內文欄位
        conn.execute("ALTER TABLE history ADD COLUMN description TEXT")
        conn.commit()
    return conn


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
    conn.execute(
        "INSERT OR REPLACE INTO applied(url, mkey, note, ts) VALUES(?,?,?,?)",
        (url, mkey, note, int(time.time())),
    )
    conn.commit()


def del_applied(conn, url: str) -> int:
    n = conn.execute("DELETE FROM applied WHERE url=?", (url,)).rowcount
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
    conn.executemany(
        "INSERT OR REPLACE INTO history(uid, ts, line, source, title, company, location, url, score, reason, "
        "description) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        [(j.uid, now, j.line, j.source, j.title, j.company, j.location, j.url, j.score, j.reason,
          (j.description or "")[:HISTORY_DESC_MAX] or None) for j in jobs],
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


def search_history(conn, query: str = "", limit: int = 20) -> list[tuple]:
    sql = "SELECT ts, line, title, company, location, url, score FROM history"
    params: list = []
    if query:
        sql += " WHERE title LIKE ? OR company LIKE ? OR location LIKE ?"
        params = [f"%{query}%"] * 3
    sql += " ORDER BY ts DESC, score DESC LIMIT ?"
    return conn.execute(sql, [*params, limit]).fetchall()
