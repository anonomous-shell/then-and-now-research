"""
Central research database (SQLite).

One database is shared by every editor using this server, so
projects, queries, search results, duplicate fingerprints and
research history are reused instead of searched again.
"""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

from config import DATABASE_PATH


SCHEMA = """
CREATE TABLE IF NOT EXISTS editors (
    name          TEXT PRIMARY KEY,
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL,
    password_hash TEXT,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    active        INTEGER NOT NULL DEFAULT 1,
    research_access TEXT NOT NULL DEFAULT 'detailed'
);

CREATE TABLE IF NOT EXISTS projects (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    mode             TEXT NOT NULL,              -- script | manual
    research_mode    TEXT NOT NULL DEFAULT 'detailed', -- detailed | then_now
    created_by       TEXT,
    created_at       TEXT NOT NULL,
    settings_json    TEXT NOT NULL,
    script_text      TEXT,
    production_title TEXT,
    production_years TEXT,
    analyzer         TEXT,                       -- rules | ai
    status           TEXT NOT NULL DEFAULT 'draft'
);

CREATE TABLE IF NOT EXISTS cast_members (
    id           INTEGER PRIMARY KEY,
    project_id   INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    actor        TEXT NOT NULL,
    character    TEXT,
    section_text TEXT,
    notes_json   TEXT NOT NULL DEFAULT '{}',     -- entities, skipped sentences
    enabled      INTEGER NOT NULL DEFAULT 1
);

-- The research requirement ("find Caroline Catz with Michael Higgs").
CREATE TABLE IF NOT EXISTS intents (
    id             INTEGER PRIMARY KEY,
    cast_member_id INTEGER NOT NULL REFERENCES cast_members(id) ON DELETE CASCADE,
    position       INTEGER NOT NULL,
    category       TEXT NOT NULL,
    label          TEXT NOT NULL,
    goal           TEXT,
    evidence       TEXT,
    params_json    TEXT NOT NULL DEFAULT '{}',
    enabled        INTEGER NOT NULL DEFAULT 1
);

-- One way of searching for an intent.
CREATE TABLE IF NOT EXISTS queries (
    id          INTEGER PRIMARY KEY,
    intent_id   INTEGER NOT NULL REFERENCES intents(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    template_id TEXT,
    status      TEXT NOT NULL DEFAULT 'accepted', -- accepted | rejected
    reasons     TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    status      TEXT NOT NULL,                   -- queued | running | done | failed | cancelled
    phase       TEXT,
    done        INTEGER NOT NULL DEFAULT 0,
    total       INTEGER NOT NULL DEFAULT 0,
    message     TEXT,
    refresh     INTEGER NOT NULL DEFAULT 0,
    created_by  TEXT,
    started_at  TEXT,
    finished_at TEXT,
    scope_json  TEXT,                            -- {"cast_member_ids", "intent_ids"} or NULL = whole project
    queued_at   TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    cancelled_by TEXT
);

CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, id);

-- Query log: every (query, source) request, for the audit trail.
CREATE TABLE IF NOT EXISTS search_runs (
    id            INTEGER PRIMARY KEY,
    job_id        INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
    query_id      INTEGER REFERENCES queries(id) ON DELETE CASCADE,
    source_id     TEXT NOT NULL,
    adapted_query TEXT NOT NULL,
    requested     INTEGER NOT NULL,
    returned      INTEGER NOT NULL DEFAULT 0,
    from_cache    INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS results (
    id              INTEGER PRIMARY KEY,
    project_id      INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    cast_member_id  INTEGER REFERENCES cast_members(id) ON DELETE CASCADE,
    intent_id       INTEGER REFERENCES intents(id) ON DELETE CASCADE,
    query_id        INTEGER REFERENCES queries(id) ON DELETE CASCADE,
    search_run_id   INTEGER REFERENCES search_runs(id) ON DELETE CASCADE,
    job_id          INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
    source_id       TEXT NOT NULL,
    rank            INTEGER,
    title           TEXT,
    page_url        TEXT,
    image_url       TEXT,
    thumbnail_url   TEXT,
    width           INTEGER,
    height          INTEGER,
    found_at        TEXT NOT NULL,
    identity_status TEXT,        -- verified | name_match | unverified | rejected
    identity_score  INTEGER,
    face_similarity REAL,
    identity_notes  TEXT,
    group_key       TEXT,        -- same photograph -> same key
    is_primary      INTEGER NOT NULL DEFAULT 1,
    hidden_reason   TEXT         -- wrong_person | too_small | NULL
);

CREATE INDEX IF NOT EXISTS results_cast ON results(cast_member_id, intent_id);
CREATE INDEX IF NOT EXISTS results_job ON results(job_id);

CREATE TABLE IF NOT EXISTS search_cache (
    cache_key   TEXT PRIMARY KEY,                -- engine + adapted query
    source_id   TEXT NOT NULL,
    query       TEXT NOT NULL,
    items_json  TEXT NOT NULL,
    exhausted   INTEGER NOT NULL DEFAULT 0,      -- engine had no more pages
    fetched_at  TEXT NOT NULL
);

-- Per-image fingerprints, shared by every project and editor.
CREATE TABLE IF NOT EXISTS fingerprints (
    thumb_url   TEXT PRIMARY KEY,
    dhash       TEXT,
    faces       BLOB,
    face_count  INTEGER,
    face_px     TEXT,                            -- JSON widths of each face
    thumb_w     INTEGER,
    thumb_h     INTEGER,
    error       TEXT,
    fetched_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS image_sizes (
    image_url  TEXT PRIMARY KEY,
    width      INTEGER,
    height     INTEGER,
    fetched_at TEXT NOT NULL
);

-- Editor behaviour, used to learn which query formats work. Stored
-- with its own copy of the query context so it survives re-runs.
CREATE TABLE IF NOT EXISTS feedback (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    image_key   TEXT NOT NULL,                   -- normalised image URL
    intent_id   INTEGER,
    category    TEXT,
    found_by    TEXT NOT NULL DEFAULT '[]',      -- [{template_id, query, source_id}]
    editor      TEXT NOT NULL DEFAULT '',
    verdict     TEXT NOT NULL,                   -- selected | useful | not_useful
    created_at  TEXT NOT NULL,
    UNIQUE (project_id, image_key, intent_id, editor, verdict)
);

CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key  TEXT PRIMARY KEY,
    model      TEXT NOT NULL,
    response   TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


_local = threading.local()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    """One connection per thread; background jobs run in their own threads."""

    connection = getattr(_local, "connection", None)

    if connection is None:

        os.makedirs(os.path.dirname(DATABASE_PATH), exist_ok=True)

        connection = sqlite3.connect(DATABASE_PATH, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=NORMAL")

        _local.connection = connection

    return connection


# Columns added after a table first shipped: (table, column, definition).
MIGRATIONS = [
    ("fingerprints", "face_px", "TEXT"),
    ("editors", "password_hash", "TEXT"),
    ("editors", "is_admin", "INTEGER NOT NULL DEFAULT 0"),
    ("editors", "active", "INTEGER NOT NULL DEFAULT 1"),
    # Two research modes. Every project made before they existed is a
    # Detailed Research project, and every existing editor keeps Detailed
    # Research only, so the defaults preserve what they could do before.
    ("projects", "research_mode", "TEXT NOT NULL DEFAULT 'detailed'"),   # detailed | then_now
    ("editors", "research_access", "TEXT NOT NULL DEFAULT 'detailed'"),  # detailed | then_now | both
    # The shared search queue: what a waiting job will search, when it
    # joined the queue, and cancellation.
    ("jobs", "scope_json", "TEXT"),
    ("jobs", "queued_at", "TEXT"),
    ("jobs", "cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "cancelled_by", "TEXT")
]


def init_db():

    connection = connect()

    connection.executescript(SCHEMA)

    for table, column, definition in MIGRATIONS:

        columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}

        if column not in columns:
            with connection:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    # "The actor during the show" used to share the "character" category;
    # it is now its own "then" image purpose. Only rows still needing the
    # change are touched, so this is safe to run on every start.
    with connection:
        connection.execute(
            "UPDATE intents SET category = 'then' "
            "WHERE category = 'character' AND json_extract(params_json, '$.kind') = 'era'"
        )


def execute(sql, params=()):

    connection = connect()

    with connection:
        cursor = connection.execute(sql, params)

    return cursor


def executemany(sql, rows):

    connection = connect()

    with connection:
        connection.executemany(sql, rows)


def query(sql, params=()):
    return connect().execute(sql, params).fetchall()


def query_one(sql, params=()):
    return connect().execute(sql, params).fetchone()


def insert(table, **values):

    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)

    cursor = execute(
        f"INSERT INTO {table} ({columns}) VALUES ({marks})",
        tuple(values.values())
    )

    return cursor.lastrowid


def loads(text, default=None):

    if not text:
        return {} if default is None else default

    try:
        return json.loads(text)
    except ValueError:
        return {} if default is None else default


def dumps(value):
    return json.dumps(value, ensure_ascii=False)
