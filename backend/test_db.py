import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

import db
import main
import migrate_sqlite_to_postgres as mig


def test_missing_database_url(monkeypatch):  # no PostgreSQL needed
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.close()
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        db.init()


def test_init_is_idempotent_and_concurrency_safe(pg):
    ts = [threading.Thread(target=db.init) for _ in range(4)]  # simultaneous cold starts
    [t.start() for t in ts]
    [t.join() for t in ts]
    db.init()
    with db.db() as c:
        assert [r["version"] for r in c.execute("SELECT version FROM schema_migrations ORDER BY version")] == [1, 2, 3]


def test_ordering_ancestry_and_unicode(pg):
    db.init()
    db.create_thread("a", None, [("user", "q1 ✓"), ("assistant", "a1")])
    db.create_thread("b", "a", [("user", "q2"), ("assistant", "a2")], {"effective_constraints": {"language": "go"}, "summary": "s"})
    db.add_messages("a", [("user", "q3"), ("assistant", "a3")])  # added after the fork
    assert [m["content"] for m in db.get_thread_messages("a")] == ["q1 ✓", "a1", "q3", "a3"]
    assert [m["content"] for m in db.get_thread_ancestry("b")] == ["q1 ✓", "a1", "q3", "a3", "q2", "a2"]
    assert db.get_thread_ancestry(None) == [] and db.get_thread_ancestry("nope") == []
    assert [t["id"] for t in db.all_threads()] == ["a", "b"]
    assert db.all_threads()[0]["edge"] is None and db.all_threads()[1]["edge"]["effective_constraints"] == {"language": "go"}
    assert db.get_thread_messages("a")[0]["created_at"][4] == "-" and len(db.get_thread_messages("a")[0]["created_at"]) == 19
    assert db.all_threads()[0]["title"] == "q1 ✓"


def test_delete_subtree_cascades(pg):
    db.init()
    e = {"effective_constraints": {}, "summary": ""}
    db.create_thread("r", None, [("user", "x"), ("assistant", "y")])
    db.create_thread("c", "r", [("user", "x")], e)
    db.create_thread("g", "c", [("user", "x")], e)
    db.create_thread("other", None, [("user", "x")])
    assert db.delete_thread("c") and not db.delete_thread("c")
    assert [t["id"] for t in db.all_threads()] == ["r", "other"]
    with db.db() as c:
        assert c.execute("SELECT count(*) AS n FROM edge_constraints").fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM messages WHERE thread_id IN ('c','g')").fetchone()["n"] == 0


def test_integrity_errors_and_rollback(pg):
    db.init()
    db.create_thread("a", None)
    with pytest.raises(db.IntegrityError):
        db.create_thread("a", None)  # duplicate id
    with pytest.raises(db.IntegrityError):
        db.create_thread("x", "missing-parent")  # FK still enforced
    with pytest.raises(db.IntegrityError):
        db.add_messages("a", [("user", "ok"), ("robot", "bad role")])  # CHECK still enforced
    assert db.get_thread_messages("a") == []  # the whole batch rolled back


def test_concurrent_overrides_do_not_lose_updates(pg):
    db.init()
    db.create_thread("r", None)
    db.create_thread("c", "r", edge={"effective_constraints": {}, "summary": ""})
    fields = {"language": "go", "database": "pg", "style_rules": ["x"]}
    ts = [threading.Thread(target=db.set_override, args=("c", {k: v})) for k, v in fields.items()]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert db.get_edge("c")["overrides"] == fields


def test_database_outage_returns_503(pg, monkeypatch):
    monkeypatch.setattr(main, "llm", lambda m, **kw: "ok")
    with TestClient(main.app) as client:
        def boom(*a, **k):
            raise db.OperationalError("connection refused")
        monkeypatch.setattr(db, "all_threads", boom)
        r = client.get("/api/graph")
        assert r.status_code == 503 and r.json() == {"detail": "database unavailable"}


def test_duplicate_thread_id_is_409(pg, monkeypatch):
    monkeypatch.setattr(main, "llm", lambda m, **kw: "ok")
    with TestClient(main.app) as client:
        assert client.post("/api/threads", json={"id": "t1"}).status_code == 201
        assert client.post("/api/threads", json={"id": "t1"}).status_code == 409


def make_sqlite(path, version=3):
    s = sqlite3.connect(path)
    s.executescript(
        """
        CREATE TABLE threads (id TEXT PRIMARY KEY, parent_id TEXT, title TEXT NOT NULL DEFAULT '', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE messages (id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE edge_constraints (child_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL, constraints TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', overrides TEXT NOT NULL DEFAULT '{}');
        INSERT INTO threads VALUES ('child', 'root', 'kid', '2026-01-02 03:04:05');   -- child inserted BEFORE its parent on purpose
        INSERT INTO threads VALUES ('root', NULL, 'rootq', '2026-01-01 00:00:00');
        INSERT INTO messages VALUES ('m1', 'root', 'user', 'hello ✓', '2026-01-01 00:00:00');
        INSERT INTO messages VALUES ('m2', 'root', 'assistant', 'hi', '2026-01-01 00:00:00');
        INSERT INTO messages VALUES ('m3', 'child', 'user', 'fork q', '2026-01-02 03:04:05');
        INSERT INTO edge_constraints VALUES ('child', 'root', '{"language": "python", "style_rules": ["a"]}', 'sum', '{"language": "go"}');
        """
    )
    s.execute(f"PRAGMA user_version = {version}")
    s.commit()
    s.close()


def test_sqlite_import(pg, tmp_path):
    src = tmp_path / "old.db"
    make_sqlite(src)
    before = src.read_bytes()
    counts = mig.import_data(*mig.read_sqlite(src))
    assert counts == (2, 3, 1)
    assert src.read_bytes() == before  # SQLite file untouched
    assert [t["id"] for t in db.all_threads()] == ["root", "child"]  # parents first
    assert [m["content"] for m in db.get_thread_messages("root")] == ["hello ✓", "hi"]
    assert db.get_thread_messages("child")[0]["created_at"] == "2026-01-02 03:04:05"
    e = db.get_edge("child")
    assert e["overrides"] == {"language": "go"} and e["effective_constraints"]["language"] == "go" and e["summary"] == "sum"
    with pytest.raises(SystemExit, match="already contains threads"):
        mig.import_data(*mig.read_sqlite(src))  # refuses to import twice


def test_sqlite_import_rejects_wrong_version(tmp_path):  # no PostgreSQL needed
    src = tmp_path / "old.db"
    make_sqlite(src, version=1)
    with pytest.raises(SystemExit, match="schema version"):
        mig.read_sqlite(src)


def test_delete_api(pg, monkeypatch):
    monkeypatch.setattr(main, "llm", lambda m, **kw: "ok")
    with TestClient(main.app) as client:
        client.post("/api/threads", json={"id": "t1", "content": "hi"})
        r = client.delete("/api/threads/t1")
        assert r.status_code == 200 and r.json() == {"nodes": [], "edges": []}
        assert client.delete("/api/threads/t1").status_code == 404
