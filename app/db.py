import sqlite3
from pathlib import Path

from flask import current_app, g


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    encrypted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    base_url TEXT NOT NULL,
    api_token TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK(source_type IN ('cluster', 'standalone')),
    enabled INTEGER NOT NULL DEFAULT 1,
    last_checked INTEGER,
    last_error TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    node_key TEXT NOT NULL,
    name TEXT NOT NULL,
    is_local INTEGER NOT NULL,
    status TEXT NOT NULL,
    xray_state TEXT NOT NULL,
    panel_version TEXT NOT NULL DEFAULT '',
    xray_version TEXT NOT NULL DEFAULT '',
    cpu_percent REAL NOT NULL DEFAULT 0,
    memory_percent REAL NOT NULL DEFAULT 0,
    disk_percent REAL NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    last_heartbeat INTEGER NOT NULL DEFAULT 0,
    config_dirty INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY(source_id, node_key)
);
CREATE TABLE IF NOT EXISTS clients (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    enabled INTEGER NOT NULL,
    online INTEGER NOT NULL,
    up INTEGER NOT NULL,
    down INTEGER NOT NULL,
    ip_count INTEGER NOT NULL,
    last_online INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY(source_id, email)
);
CREATE TABLE IF NOT EXISTS client_connections (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    node_key TEXT NOT NULL,
    client_email TEXT NOT NULL,
    ip_hash TEXT NOT NULL,
    ip_ciphertext TEXT NOT NULL,
    ip_version INTEGER NOT NULL CHECK(ip_version IN (4, 6)),
    country_code TEXT NOT NULL DEFAULT '',
    country_name TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    asn INTEGER,
    as_org TEXT NOT NULL DEFAULT '',
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(source_id, node_key, client_email, ip_hash)
);
CREATE TABLE IF NOT EXISTS alerts (
    fingerprint TEXT PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    active INTEGER NOT NULL,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    last_notified INTEGER NOT NULL DEFAULT 0,
    resolved_at INTEGER,
    occurrences INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS poll_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at INTEGER NOT NULL,
    finished_at INTEGER NOT NULL,
    source_count INTEGER NOT NULL,
    error_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_active ON alerts(active, severity, last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_nodes_updated ON nodes(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_clients_updated ON clients(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_connections_active ON client_connections(active, last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_connections_client ON client_connections(client_email, last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_connections_last_seen ON client_connections(last_seen);
"""


def connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=10000")
    return connection


def init_database(path: str) -> None:
    with connect(path) as connection:
        connection.executescript(SCHEMA)


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE_PATH"])
    return g.db


def close_db(_error=None) -> None:
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def is_setup(connection: sqlite3.Connection) -> bool:
    return connection.execute("SELECT EXISTS(SELECT 1 FROM users)").fetchone()[0] == 1


def set_setting(connection: sqlite3.Connection, key: str, value: str, encrypted: bool = False) -> None:
    connection.execute(
        "INSERT INTO settings(key,value,encrypted) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, encrypted=excluded.encrypted",
        (key, value, int(encrypted)),
    )


def get_setting(connection: sqlite3.Connection, key: str, default: str = "") -> str:
    row = connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return str(row["value"]) if row else default
