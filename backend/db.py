import os
import threading
import uuid
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

# Re-exported so callers (main.py) don't need to import the driver.
IntegrityError = psycopg.IntegrityError
OperationalError = psycopg.OperationalError  # also covers psycopg_pool.PoolTimeout

POOL_MAX = int(os.environ.get("DB_POOL_MAX", "10"))
MIGRATION_LOCK = 727_001  # arbitrary pg_advisory_xact_lock key: serialises concurrent init() calls

# Schema versions are recorded in `schema_migrations` (PostgreSQL has no PRAGMA user_version).
# `seq` replaces SQLite's implicit rowid: an explicit, monotonically increasing insertion order
# used for every ORDER BY below. Timestamps are UTC, and are formatted as 'YYYY-MM-DD HH:MM:SS'
# on read so the API output is identical to the SQLite version.
SCHEMA_V1 = """
CREATE TABLE threads (
    seq        BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    id         TEXT PRIMARY KEY,
    parent_id  TEXT REFERENCES threads(id),
    title      TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE TABLE messages (
    seq        BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    id         TEXT PRIMARY KEY,
    thread_id  TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content    TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX idx_threads_parent  ON threads(parent_id);
CREATE INDEX idx_messages_thread ON messages(thread_id, seq);
"""

# One row per forked thread: `constraints` = INHERITED constraints (parent's effective set at fork
# time, JSONB) and the compressed parent context that replaces the full ancestry in its LLM calls.
SCHEMA_V2 = """
CREATE TABLE edge_constraints (
    child_id    TEXT PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE,
    parent_id   TEXT NOT NULL REFERENCES threads(id),
    constraints JSONB NOT NULL,
    summary     TEXT NOT NULL DEFAULT ''
);
"""

# Local overrides (JSONB object). Existing rows start with none.
SCHEMA_V3 = "ALTER TABLE edge_constraints ADD COLUMN overrides JSONB NOT NULL DEFAULT '{}';"

MIGRATIONS = [(1, SCHEMA_V1), (2, SCHEMA_V2), (3, SCHEMA_V3)]

TS = "to_char({0}, 'YYYY-MM-DD HH24:MI:SS')"

# Target thread up to the root (depth 0 = target), then messages oldest-ancestor-first.
# seq is insertion order, so it breaks created_at ties (1-second resolution).
ANCESTRY_SQL = """
WITH RECURSIVE chain(id, parent_id, depth) AS (
    SELECT id, parent_id, 0 FROM threads WHERE id = %s
    UNION ALL
    SELECT t.id, t.parent_id, chain.depth + 1
    FROM threads t JOIN chain ON t.id = chain.parent_id
)
SELECT m.role, m.content
FROM chain JOIN messages m ON m.thread_id = chain.id
ORDER BY chain.depth DESC, m.seq
"""

_pool = None
_pool_lock = threading.Lock()


def _get_pool():
    """Lazily open the connection pool. DATABASE_URL is read here, not at import, because
    main.py calls load_dotenv() after importing this module."""
    global _pool
    with _pool_lock:
        if _pool is None:
            url = os.environ.get("DATABASE_URL")
            if not url:
                raise RuntimeError("DATABASE_URL is not set (e.g. postgresql://user:password@host:5432/dbname)")
            pool = ConnectionPool(
                url,
                min_size=1,
                max_size=POOL_MAX,
                kwargs={
                    "row_factory": dict_row,
                    "prepare_threshold": None,  # None: safe behind PgBouncer
                    "client_encoding": "UTF8",  # never return bytes, even from a SQL_ASCII database
                },
                check=ConnectionPool.check_connection,  # drop connections a proxy/server closed while idle
                open=False,
            )
            pool.open(wait=True, timeout=15)
            _pool = pool
        return _pool


def close():
    """Close the pool (app shutdown, tests)."""
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    if pool:
        pool.close()


@contextmanager
def db():
    # Pool connection context: commit on success, rollback on error, then returned to the pool.
    with _get_pool().connection() as conn:
        yield conn


def init():
    """Bring the database to the latest schema. Safe to call on every startup, and from several
    workers at once: all steps run in one transaction behind an advisory lock (PostgreSQL DDL is
    transactional, so a failure leaves nothing half-applied)."""
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
        c.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY,"
            " applied_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'))"
        )
        applied = {r["version"] for r in c.execute("SELECT version FROM schema_migrations")}
        for version, sql in MIGRATIONS:
            if version not in applied:
                c.execute(sql)
                c.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))


def _edge(r):
    """The ONLY place effective constraints are computed: overrides win over inherited."""
    inherited, overrides = r["constraints"], r["overrides"]  # JSONB arrives as dicts
    return {
        "inherited_constraints": inherited,
        "overrides": overrides,
        "effective_constraints": {**inherited, **overrides},
        "summary": r["summary"],
    }


def thread_exists(thread_id):
    with db() as c:
        return c.execute("SELECT 1 FROM threads WHERE id = %s", (thread_id,)).fetchone() is not None


def _append(c, thread_id, msgs):
    with c.cursor() as cur:
        cur.executemany(
            "INSERT INTO messages (id, thread_id, role, content) VALUES (%s, %s, %s, %s)",
            [(uuid.uuid4().hex, thread_id, role, text) for role, text in msgs],
        )
    c.execute(
        "UPDATE threads SET title = left(%s, 60) WHERE id = %s AND title = ''",
        (msgs[0][1], thread_id),
    )


def create_thread(thread_id, parent_id, msgs=(), edge=None):
    """Insert a thread, its edge ({"effective_constraints", "summary"} of the parent, stored as the
    fork's inherited set, overrides empty) and first messages in one transaction."""
    with db() as c:
        c.execute("INSERT INTO threads (id, parent_id) VALUES (%s, %s)", (thread_id, parent_id))
        if edge:
            c.execute(
                "INSERT INTO edge_constraints (child_id, parent_id, constraints, summary) VALUES (%s, %s, %s, %s)",
                (thread_id, parent_id, Jsonb(edge["effective_constraints"]), edge["summary"]),
            )
        if msgs:
            _append(c, thread_id, msgs)


def add_messages(thread_id, msgs):
    """Append (role, content) pairs atomically."""
    with db() as c:
        _append(c, thread_id, msgs)


def delete_thread(thread_id):
    """Delete a thread and all its descendants in one transaction. False if it doesn't exist.
    threads.parent_id has no ON DELETE CASCADE, so the subtree is selected explicitly; messages
    cascade from threads. Edge rows are removed first because edge_constraints.parent_id has no
    cascade either and PostgreSQL may check it before the child_id cascade has run."""
    subtree = (
        "WITH RECURSIVE sub(id) AS (SELECT %s::text UNION ALL"
        " SELECT t.id FROM threads t JOIN sub ON t.parent_id = sub.id)"
    )
    with db() as c:
        c.execute(f"{subtree} DELETE FROM edge_constraints WHERE child_id IN (SELECT id FROM sub)", (thread_id,))
        return c.execute(f"{subtree} DELETE FROM threads WHERE id IN (SELECT id FROM sub)", (thread_id,)).rowcount > 0


def get_thread_messages(thread_id):
    with db() as c:
        return c.execute(
            f"SELECT id, role, content, {TS.format('created_at')} AS created_at"
            " FROM messages WHERE thread_id = %s ORDER BY seq",
            (thread_id,),
        ).fetchall()


def all_threads():
    """Every thread, oldest first, each with its ordered `messages` list and `edge` (None for roots)."""
    with db() as c:
        threads = [
            dict(r, messages=[], edge=_edge(r) if r["constraints"] is not None else None)
            for r in c.execute(
                f"SELECT t.id, t.parent_id, t.title, {TS.format('t.created_at')} AS created_at,"
                " e.constraints, e.overrides, e.summary"
                " FROM threads t LEFT JOIN edge_constraints e ON e.child_id = t.id ORDER BY t.seq"
            )
        ]
        by_id = {t["id"]: t for t in threads}
        for m in c.execute(
            f"SELECT id, thread_id, role, content, {TS.format('created_at')} AS created_at FROM messages ORDER BY seq"
        ):
            by_id[m["thread_id"]]["messages"].append(
                {k: m[k] for k in ("id", "role", "content", "created_at")}
            )
    return threads


def get_thread_ancestry(thread_id):
    """Root-thread messages ... this thread's messages, as [{"role", "content"}, ...].

    Returns [] for an unknown or None thread_id, so callers can pass a parent_id directly.
    """
    with db() as c:
        return c.execute(ANCESTRY_SQL, (thread_id,)).fetchall()


def get_edge(thread_id):
    """Constraint state + summary for a forked thread, None for a root thread."""
    with db() as c:
        r = c.execute("SELECT * FROM edge_constraints WHERE child_id = %s", (thread_id,)).fetchone()
    return r and _edge(r)


def _update(child_id, expr, arg):
    # `expr` is a constant from this module; the single UPDATE ... RETURNING is atomic (the row is
    # locked), so concurrent writers can't lose updates.
    with db() as c:
        r = c.execute(
            f"UPDATE edge_constraints SET overrides = {expr} WHERE child_id = %s RETURNING *", (arg, child_id)
        ).fetchone()
    return r and _edge(r)


def set_override(child_id, patch):
    """Merge {field: value} into a fork's overrides (arrays replace). None if the thread has no parent edge."""
    return _update(child_id, "overrides || %s", Jsonb(patch))


def revoke_override(child_id, field):
    """Drop one field from a fork's overrides. None if the thread has no parent edge."""
    return _update(child_id, "overrides - %s::text", field)
