"""AC-16: the staleness check costs one query and refuses exactly today's cases.

Runs against the disposable TEST_MODERATION_DB_URL database (skips without it).
"""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from app.moderation_hold import StaleGeneration, assert_current


class _CountingConn:
    def __init__(self, conn):
        self._conn, self.executes = conn, 0

    def execute(self, *args, **kwargs):
        self.executes += 1
        return self._conn.execute(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _running_job(conn, child, classroom, status="running"):
    job = str(uuid4())
    conn.execute("""insert into jobs(id,status,input_text,title,profile_id,classroom_id,moderation_mode,generation_epoch)
      values (%s,%s,'A dog runs.','Synthetic title',%s,%s,'teacher_review_v1',2)""", (job, status, child, classroom))
    return job


def test_current_job_is_one_query(held_database):
    conn, child, classroom, _, _ = held_database
    job = _running_job(conn, child, classroom)
    counting = _CountingConn(conn)

    row = assert_current(counting, job, 2)

    assert str(row["id"]) == job and row["generation_epoch"] == 2
    assert counting.executes == 1


def test_changed_epoch_is_stale(held_database):
    conn, child, classroom, _, _ = held_database
    job = _running_job(conn, child, classroom)
    with pytest.raises(StaleGeneration):
        assert_current(conn, job, 3)


def test_inactive_status_is_stale(held_database):
    conn, child, classroom, _, _ = held_database
    job = _running_job(conn, child, classroom, status="awaiting_teacher")
    with pytest.raises(StaleGeneration):
        assert_current(conn, job, 2)


@pytest.mark.parametrize("change", [
    "removed_at=now()",
    "password_reset_version=password_completed_version+1",
])
def test_inactive_author_is_stale(held_database, change):
    conn, child, classroom, _, _ = held_database
    job = _running_job(conn, child, classroom)
    conn.execute(f"update profiles set {change} where id=%s", (child,))
    with pytest.raises(StaleGeneration):
        assert_current(conn, job, 2)


def test_undecided_review_is_stale(held_database):
    conn, child, classroom, _, _ = held_database
    job = _running_job(conn, child, classroom)
    conn.execute("""insert into job_moderation_reviews(id,job_id,kind,subject_id,subject_version,subject,
      policy_version,settings_snapshot,classifier_evidence,return_node)
      values (%s,%s,'title','title','v1',%s,'teacher_review_policy_v1',%s,%s,'input_gate')""", (
        uuid4(), job, Jsonb({"title": "Synthetic title"}), Jsonb({}), Jsonb([])))
    with pytest.raises(StaleGeneration):
        assert_current(conn, job, 2)


def test_missing_job_is_stale(held_database):
    conn, _, _, _, _ = held_database
    with pytest.raises(StaleGeneration):
        assert_current(conn, str(uuid4()), 2)
