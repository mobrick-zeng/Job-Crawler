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
"""


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.executescript(SCHEMA)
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
    cutoff = int(time.time()) - days * 86400
    conn.execute("DELETE FROM seen WHERE ts < ?", (cutoff,))
    conn.execute("DELETE FROM scores WHERE ts < ?", (cutoff,))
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
