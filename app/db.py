"""SQLite 存储层。"""
import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS screens (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    x REAL NOT NULL,
    zone_bottom REAL NOT NULL,
    zone_top REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS seats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    x REAL NOT NULL,
    z REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'normal'
        CHECK (status IN ('normal', 'confirmed', 'pending')),
    screen_id INTEGER REFERENCES screens(id)
);
CREATE TABLE IF NOT EXISTS baffles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL DEFAULT '',
    x REAL NOT NULL,
    z_bottom REAL NOT NULL,
    z_top REAL NOT NULL
);
"""

# 两块屏：主屏、备用屏（初始同位，可录入/试摆修改）
DEFAULT_SCREENS = [
    (1, "主屏", 0.0, 4.0, 6.0),
    (2, "备用屏", 0.0, 4.0, 6.0),
]


def get_db_path():
    return os.environ.get(
        "DATABASE_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "app.db"),
    )


def connect(path=None):
    path = path or get_db_path()
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")  # 多 worker 并发写时等待而非立即报错
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) AS c FROM screens").fetchone()["c"] == 0:
        conn.executemany(
            "INSERT INTO screens (id, name, x, zone_bottom, zone_top)"
            " VALUES (?, ?, ?, ?, ?)",
            DEFAULT_SCREENS,
        )
        conn.commit()


@contextmanager
def write_tx(conn):
    """写事务：立即取写锁，保证“读-改-写”在并发下不交错。"""
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
