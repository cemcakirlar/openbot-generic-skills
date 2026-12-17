"""Read-only SQLite access that works with drive letters, spaces and Unicode.

``Path.as_uri()`` produces the correct ``file:`` URI on Linux, macOS and
Windows, and ``?mode=ro`` opens the database without creating or changing it.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path


def connect_ro(path: str | os.PathLike[str]) -> sqlite3.Connection:
    db_path = Path(path).expanduser()
    if not db_path.is_file():
        raise FileNotFoundError(str(db_path))
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row[0] for row in rows]


def columns(conn: sqlite3.Connection, table: str) -> list[str]:
    if table not in tables(conn):
        raise ValueError(f"no such table: {table}")
    quoted = '"' + table.replace('"', '""') + '"'
    rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
    return [row[1] for row in rows]
