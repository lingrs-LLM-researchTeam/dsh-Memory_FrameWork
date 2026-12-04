"""Regression tests: source.revoke must be idempotent under same-parameter retry.

Before the fix, the revision check ran before the already-revoked check, so a
caller retrying a successful revoke with the original expected_revision got a
409 revision_conflict instead of the current revoked state, even though the
revoked early-return branch existed. The branch was unreachable for exactly
the retry it was written for.
"""

import pytest
from memory_framework.engine import Engine, DomainError


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path / "memory.db")
    e.execute(
        "workspace.upsert",
        {"id": "a", "name": "a", "path": "/a", "instance_id": "test"},
        channel="host",
    )
    e.execute("session.upsert", {"id": "a1", "workspace_id": "a"}, channel="host")
    yield e
    e.close()


def admin(e, op, p=None, sid="a1"):
    return e.execute(op, p, sid, "admin")


def make_source(e):
    m = admin(e, "memory.create", {"content": "SQLite 任务状态持久化", "scope": "session"})
    return m["source_ids"][0], m["id"]


def test_revoke_retry_with_same_revision_is_idempotent(engine):
    source_id, _ = make_source(engine)
    first = admin(engine, "source.revoke", {"id": source_id, "expected_revision": 1})
    assert first["status"] == "revoked"
    # The first call returns only {"id", "status"}; compare the retry against
    # the stored row instead.
    with engine.db.transaction() as db:
        stored_rev = engine._row(db, "sources", source_id)["revision"]
    retry = admin(engine, "source.revoke", {"id": source_id, "expected_revision": 1})
    assert retry["status"] == "revoked"
    assert retry["revision"] == stored_rev


def test_revoke_retry_has_no_side_effects(engine):
    source_id, memory_id = make_source(engine)
    admin(engine, "source.revoke", {"id": source_id, "expected_revision": 1})
    with engine.db.transaction() as db:
        source_rev = engine._row(db, "sources", source_id)["revision"]
        memory_rev = engine._row(db, "memories", memory_id)["revision"]
    admin(engine, "source.revoke", {"id": source_id, "expected_revision": 1})
    with engine.db.transaction() as db:
        assert engine._row(db, "sources", source_id)["revision"] == source_rev
        # A repeated invalidation would bump the memory revision again (and
        # re-emit memory.invalidated); a true no-op retry must not.
        assert engine._row(db, "memories", memory_id)["revision"] == memory_rev


def test_revoke_with_stale_revision_still_conflicts(engine):
    source_id, _ = make_source(engine)
    with pytest.raises(DomainError) as ex:
        admin(engine, "source.revoke", {"id": source_id, "expected_revision": 99})
    assert ex.value.code == "revision_conflict"
